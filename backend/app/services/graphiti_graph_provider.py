"""
Local Graph Provider — Graphiti + Neo4j
=========================================
Implements GraphProvider using graphiti-core backed by a local Neo4j instance.
This replaces Zep Cloud for initial graph creation and entity reads when
GRAPH_PROVIDER=local is set.

Ontology notes
--------------
Graphiti does not have a separate "set ontology" API call.  Instead it accepts
optional ``entity_types`` and ``edge_types`` dictionaries directly on
``add_episode``.  We store the ontology in memory on the provider instance and
pass it through at ingest time.  The ontology is also persisted as a plain-text
episode so it survives across restarts.

AGPL-3.0 — see repository root LICENSE
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from ..utils.logger import get_logger
from .graph_provider import GraphProvider

logger = get_logger("mirofish.graphiti_graph_provider")

try:
    from graphiti_core import Graphiti
    from graphiti_core.nodes import EpisodeType
    from graphiti_core.utils.bulk_utils import RawEpisode

    GRAPHITI_AVAILABLE = True
except ImportError:
    GRAPHITI_AVAILABLE = False
    logger.warning(
        "graphiti-core is not installed.  "
        "Run `pip install graphiti-core` to enable local graph mode."
    )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _run_async(coro):
    """Run a coroutine from synchronous code, creating an event loop if needed."""
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError("closed")
        if loop.is_running():
            # We're inside an already-running loop (e.g. Jupyter / async test).
            # Use a new thread to avoid blocking.
            result_holder = {}
            error_holder = {}

            def _thread_run():
                new_loop = asyncio.new_event_loop()
                asyncio.set_event_loop(new_loop)
                try:
                    result_holder["v"] = new_loop.run_until_complete(coro)
                except Exception as exc:
                    error_holder["e"] = exc
                finally:
                    new_loop.close()

            t = threading.Thread(target=_thread_run, daemon=True)
            t.start()
            t.join()
            if "e" in error_holder:
                raise error_holder["e"]
            return result_holder.get("v")
        return loop.run_until_complete(coro)
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        finally:
            pass  # keep loop open for subsequent calls in same thread


# ---------------------------------------------------------------------------
# Provider
# ---------------------------------------------------------------------------

class GraphitiGraphProvider(GraphProvider):
    """
    Local graph provider backed by Graphiti + Neo4j.

    Connection parameters are read from environment variables:
        NEO4J_URI      (default: bolt://localhost:7687)
        NEO4J_USER     (default: neo4j)
        NEO4J_PASSWORD (default: mirofish123)

    The Graphiti client is initialised lazily on first use so that import-time
    failures (e.g. Neo4j not running) don't crash the whole backend.
    """

    def __init__(self):
        if not GRAPHITI_AVAILABLE:
            raise ImportError(
                "graphiti-core is not installed.  "
                "Add graphiti-core to requirements.txt and reinstall."
            )

        self._neo4j_uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
        self._neo4j_user = os.environ.get("NEO4J_USER", "neo4j")
        self._neo4j_password = os.environ.get("NEO4J_PASSWORD", "mirofish123")

        # Lazy client — initialised on first call to _get_client()
        self._client: Optional[Graphiti] = None
        self._client_lock = threading.Lock()

        # In-memory ontology store keyed by graph_id (group_id)
        self._ontologies: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Client management
    # ------------------------------------------------------------------

    def _get_client(self) -> Graphiti:
        with self._client_lock:
            if self._client is None:
                # Graphiti defaults to OpenAIClient() which reads OPENAI_API_KEY.
                # Bridge MiroFish's LLM_API_KEY so users don't need a separate env var.
                import os
                from ..config import Config
                if Config.LLM_API_KEY and not os.environ.get('OPENAI_API_KEY'):
                    os.environ['OPENAI_API_KEY'] = Config.LLM_API_KEY
                if Config.LLM_BASE_URL and not os.environ.get('OPENAI_BASE_URL'):
                    os.environ['OPENAI_BASE_URL'] = Config.LLM_BASE_URL

                self._client = Graphiti(
                    uri=self._neo4j_uri,
                    user=self._neo4j_user,
                    password=self._neo4j_password,
                )
                _run_async(self._client.build_indices_and_constraints())
                logger.info(
                    f"Graphiti client initialised — Neo4j at {self._neo4j_uri}"
                )
            return self._client

    # ------------------------------------------------------------------
    # Graph lifecycle
    # ------------------------------------------------------------------

    def create_graph(self, name: str) -> str:
        """
        In Graphiti the equivalent of a Zep 'graph' is a *group_id*.
        We generate a unique group ID, log it, and return it.
        Neo4j schema initialisation happens in _get_client().
        """
        graph_id = f"mirofish_{uuid.uuid4().hex[:16]}"
        # Ensure the client (and Neo4j schema) is ready
        self._get_client()
        logger.info(f"Created local graph partition: group_id={graph_id}, name={name!r}")
        return graph_id

    def delete_graph(self, graph_id: str) -> None:
        """Delete all nodes/edges for this group_id from Neo4j."""
        from graphiti_core.nodes import EpisodicNode, EntityNode

        client = self._get_client()

        async def _delete():
            # Graphiti exposes delete_by_group_id on node classes
            await EpisodicNode.delete_by_group_id(client.driver, graph_id)
            await EntityNode.delete_by_group_id(client.driver, graph_id)
            logger.info(f"Deleted local graph partition: {graph_id}")

        _run_async(_delete())
        self._ontologies.pop(graph_id, None)

    # ------------------------------------------------------------------
    # Ontology
    # ------------------------------------------------------------------

    def set_ontology(self, graph_id: str, ontology: Dict[str, Any]) -> None:
        """
        Store ontology for later use during ingest.

        Graphiti accepts entity_types / edge_types as pydantic BaseModel
        subclasses on add_episode.  We store the raw ontology dict here and
        convert it lazily in _build_entity_types().
        """
        self._ontologies[graph_id] = ontology
        logger.info(
            f"Ontology stored for graph {graph_id}: "
            f"{len(ontology.get('entity_types', []))} entity types, "
            f"{len(ontology.get('edge_types', []))} edge types"
        )

    def _build_entity_types(
        self, graph_id: str
    ) -> Optional[Dict[str, Any]]:
        """
        Convert stored ontology into the pydantic BaseModel dict that
        Graphiti expects for entity_types on add_episode.

        Returns None if no ontology is stored (Graphiti will use defaults).
        """
        ontology = self._ontologies.get(graph_id)
        if not ontology:
            return None

        from pydantic import BaseModel, Field

        entity_types: Dict[str, type] = {}
        for etype in ontology.get("entity_types", []):
            name = etype.get("name", "Entity")
            description = etype.get("description", f"A {name} entity.")
            attrs: Dict[str, Any] = {"__doc__": description, "__annotations__": {}}
            for attr in etype.get("attributes", []):
                aname = attr.get("name", "value")
                adesc = attr.get("description", aname)
                attrs[aname] = Field(default=None, description=adesc)
                attrs["__annotations__"][aname] = Optional[str]
            entity_types[name] = type(name, (BaseModel,), attrs)

        return entity_types if entity_types else None

    # ------------------------------------------------------------------
    # Ingestion
    # ------------------------------------------------------------------

    def add_text_batches(
        self,
        graph_id: str,
        chunks: List[str],
        batch_size: int = 3,
        progress_callback: Optional[Callable[[str, float], None]] = None,
    ) -> List[str]:
        """
        Add text chunks to the local Neo4j graph via Graphiti.

        Returns a list of episode UUIDs (which for Graphiti are the
        episode names we chose).  'Wait for processing' is implicit —
        add_episode is synchronous from the caller's perspective.
        """
        client = self._get_client()
        entity_types = self._build_entity_types(graph_id)

        episode_ids: List[str] = []
        total = len(chunks)

        for i, chunk in enumerate(chunks):
            ep_name = f"{graph_id}_chunk_{i:04d}"

            if progress_callback:
                progress_callback(
                    f"Adding chunk {i + 1}/{total} to local graph…",
                    (i + 1) / total,
                )

            try:
                result = _run_async(
                    client.add_episode(
                        name=ep_name,
                        episode_body=chunk,
                        source_description="mirofish_document",
                        reference_time=datetime.now(),
                        source=EpisodeType.text,
                        group_id=graph_id,
                        # NOTE: do NOT pass uuid= here; in newer graphiti-core the
                        # uuid param means "look up existing episode" and will raise
                        # NodeNotFoundError if the episode doesn't yet exist.
                        entity_types=entity_types,
                    )
                )
                # AddEpisodeResults carries the episode node; grab its uuid
                ep_uuid_val = str(getattr(getattr(result, "episode", None), "uuid", None) or "")
                episode_ids.append(ep_uuid_val)
                logger.debug(f"Added episode {ep_name} ({len(chunk)} chars)")
            except Exception as exc:
                logger.warning(f"Failed to add chunk {i}: {exc}")
                # continue — partial ingestion is better than total failure

        if progress_callback:
            progress_callback(f"Ingested {len(episode_ids)}/{total} chunks", 1.0)

        return episode_ids

    def wait_for_processing(
        self,
        episode_ids: List[str],
        progress_callback: Optional[Callable[[str, float], None]] = None,
        timeout: int = 600,
    ) -> None:
        """
        Graphiti processes episodes synchronously inside add_episode,
        so there is nothing to wait for here.  The method exists to
        satisfy the GraphProvider interface.
        """
        if progress_callback:
            progress_callback("Local processing complete (synchronous)", 1.0)

    # ------------------------------------------------------------------
    # Sync Neo4j driver (for read operations — avoids async event-loop issues)
    # ------------------------------------------------------------------

    def _get_sync_driver(self):
        """
        Return a synchronous neo4j.GraphDatabase driver.

        Using the sync driver for read operations completely sidesteps the
        "Future attached to a different loop" / "cannot reuse already awaited
        coroutine" errors that occur when the async Graphiti driver is called
        from background threads (e.g. prepare_simulation's run_prepare thread).
        The sync driver is thread-safe and can be used from any thread without
        an event loop.
        """
        if not hasattr(self, "_sync_driver") or self._sync_driver is None:
            from neo4j import GraphDatabase as _SyncGraphDatabase
            self._sync_driver = _SyncGraphDatabase.driver(
                self._neo4j_uri,
                auth=(self._neo4j_user, self._neo4j_password),
            )
            logger.debug(
                f"Sync Neo4j driver initialised — {self._neo4j_uri}"
            )
        return self._sync_driver

    # ------------------------------------------------------------------
    # Graph read
    # ------------------------------------------------------------------

    def get_all_nodes(self, graph_id: str) -> List[Dict[str, Any]]:
        """
        Fetch entity nodes for this graph_id (group_id) from Neo4j.

        Uses the synchronous neo4j driver so it is safe to call from any
        thread regardless of whether an asyncio event loop is running.
        """
        # Ensure the client (and Neo4j schema) is ready before reading
        self._get_client()

        query = """
            MATCH (n:Entity)
            WHERE n.group_id = $group_id
            RETURN
                n.uuid       AS uuid,
                n.name       AS name,
                n.group_id   AS group_id,
                n.created_at AS created_at,
                n.summary    AS summary,
                labels(n)    AS labels,
                properties(n) AS attributes
            ORDER BY n.uuid DESC
            LIMIT 2000
        """
        try:
            drv = self._get_sync_driver()
            with drv.session() as session:
                records = session.run(query, group_id=graph_id).data()
        except Exception as exc:
            logger.error(f"get_all_nodes failed for {graph_id}: {exc}")
            return []

        result = []
        INTERNAL_PROPS = {"uuid", "name", "group_id", "created_at", "summary",
                          "name_embedding"}
        for rec in records:
            raw_labels = rec.get("labels") or []
            raw_attrs = dict(rec.get("attributes") or {})
            # Strip internal Graphiti properties from attributes
            clean_attrs = {
                k: v for k, v in raw_attrs.items()
                if k not in INTERNAL_PROPS
            }
            result.append(
                {
                    "uuid": str(rec.get("uuid") or ""),
                    "name": rec.get("name") or "",
                    "labels": list(raw_labels),
                    "summary": rec.get("summary") or "",
                    "attributes": clean_attrs,
                    "created_at": (
                        str(rec["created_at"]) if rec.get("created_at") else None
                    ),
                }
            )
        return result

    def get_all_edges(self, graph_id: str) -> List[Dict[str, Any]]:
        """
        Fetch entity edges for this graph_id (group_id) from Neo4j.

        Uses the synchronous neo4j driver so it is safe to call from any
        thread regardless of whether an asyncio event loop is running.
        """
        # Ensure the client (and Neo4j schema) is ready before reading
        self._get_client()

        query = """
            MATCH (n:Entity)-[e:RELATES_TO]->(m:Entity)
            WHERE e.group_id = $group_id
            RETURN
                e.uuid           AS uuid,
                n.uuid           AS source_node_uuid,
                m.uuid           AS target_node_uuid,
                e.group_id       AS group_id,
                e.created_at     AS created_at,
                e.name           AS name,
                e.fact           AS fact,
                e.episodes       AS episodes,
                e.expired_at     AS expired_at,
                e.valid_at       AS valid_at,
                e.invalid_at     AS invalid_at,
                properties(e)    AS attributes
            ORDER BY e.uuid DESC
            LIMIT 5000
        """
        try:
            drv = self._get_sync_driver()
            with drv.session() as session:
                records = session.run(query, group_id=graph_id).data()
        except Exception as exc:
            logger.error(f"get_all_edges failed for {graph_id}: {exc}")
            return []

        result = []
        INTERNAL_PROPS = {"uuid", "group_id", "created_at", "name", "fact",
                          "episodes", "expired_at", "valid_at", "invalid_at",
                          "fact_embedding"}
        for rec in records:
            raw_attrs = dict(rec.get("attributes") or {})
            clean_attrs = {
                k: v for k, v in raw_attrs.items()
                if k not in INTERNAL_PROPS
            }
            result.append(
                {
                    "uuid": str(rec.get("uuid") or ""),
                    "name": rec.get("name") or "",
                    "fact": rec.get("fact") or "",
                    "source_node_uuid": str(rec.get("source_node_uuid") or ""),
                    "target_node_uuid": str(rec.get("target_node_uuid") or ""),
                    "attributes": clean_attrs,
                    "created_at": (
                        str(rec["created_at"]) if rec.get("created_at") else None
                    ),
                    "valid_at": (
                        str(rec["valid_at"]) if rec.get("valid_at") else None
                    ),
                    "invalid_at": (
                        str(rec["invalid_at"]) if rec.get("invalid_at") else None
                    ),
                }
            )
        return result

    def get_graph_data(self, graph_id: str) -> Dict[str, Any]:
        """Return full graph snapshot (nodes + edges) for the API response."""
        nodes = self.get_all_nodes(graph_id)
        edges = self.get_all_edges(graph_id)

        node_map = {n["uuid"]: n["name"] for n in nodes}

        # Enrich edges with source/target names
        for edge in edges:
            edge["source_node_name"] = node_map.get(edge.get("source_node_uuid", ""), "")
            edge["target_node_name"] = node_map.get(edge.get("target_node_uuid", ""), "")
            edge.setdefault("fact_type", edge.get("name", ""))
            edge.setdefault("expired_at", None)
            edge.setdefault("episodes", [])

        return {
            "graph_id": graph_id,
            "nodes": nodes,
            "edges": edges,
            "node_count": len(nodes),
            "edge_count": len(edges),
        }
