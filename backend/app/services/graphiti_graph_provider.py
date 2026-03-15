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

# Checkpoint directory for graph-build resume support
_CHECKPOINT_DIR = os.path.join(os.path.dirname(__file__), "..", "..", ".graphiti_checkpoints")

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

class _DedicatedLoop:
    """
    A single long-lived event loop running in a dedicated daemon thread.

    ALL async Graphiti calls are funnelled through this loop so that:
      • asyncio.Semaphore instances stay on one loop (no "Future attached
        to a different loop" errors).
      • Coroutine objects are never re-awaited across different loops.
      • Worker threads from Flask/threading can safely submit coroutines
        via run_coroutine_threadsafe().
    """

    _instance: "_DedicatedLoop | None" = None
    _lock = threading.Lock()

    def __init__(self):
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(
            target=self._run_forever, daemon=True, name="graphiti-event-loop"
        )
        self._thread.start()

    def _run_forever(self):
        asyncio.set_event_loop(self._loop)
        self._loop.run_forever()

    @classmethod
    def get(cls) -> "_DedicatedLoop":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls()
        return cls._instance

    @property
    def loop(self) -> asyncio.AbstractEventLoop:
        return self._loop

    def run(self, coro):
        """Submit *coro* to the dedicated loop and block until it completes."""
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result()  # blocks the calling thread


def _run_async(coro):
    """Run a coroutine from synchronous code on the dedicated event loop thread.

    This replaces the old per-call loop creation that caused "Future attached
    to a different loop" and "cannot reuse already awaited coroutine" errors
    when multiple chunks were ingested sequentially from a worker thread.
    """
    return _DedicatedLoop.get().run(coro)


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
                from ..config import Config

                # ---------------------------------------------------------------
                # LLM client selection
                # ---------------------------------------------------------------
                # In Codex mode: use GraphitiCodexLLMClient (routes all LLM
                # calls through the ChatGPT Codex OAuth endpoint, serialised
                # with rate-limit backoff).
                #
                # In api_key mode: use OpenAIGenericClient which reads
                # OPENAI_API_KEY directly.
                #
                # IMPORTANT: Set SEMAPHORE_LIMIT=1 in Codex mode so Graphiti's
                # internal concurrent gather() calls are serialised — otherwise
                # multiple internal LLM calls per episode fire simultaneously
                # and all hit the Codex rate limit together.
                # ---------------------------------------------------------------

                if Config.MODELING_BACKEND == "codex":
                    from .graphiti_codex_llm_client import GraphitiCodexLLMClient, NoOpCrossEncoder
                    llm_client = GraphitiCodexLLMClient()
                    cross_encoder = NoOpCrossEncoder()
                    # Force Graphiti's internal concurrency to 1 for Codex mode
                    if not os.environ.get("SEMAPHORE_LIMIT"):
                        os.environ["SEMAPHORE_LIMIT"] = "1"
                    max_coroutines = 1
                    logger.info(
                        "[GraphitiGraphProvider] Codex mode: using GraphitiCodexLLMClient "
                        "(SEMAPHORE_LIMIT=1, serialised) + NoOpCrossEncoder"
                    )
                else:
                    # api_key mode — bridge MiroFish's LLM_API_KEY
                    if Config.LLM_API_KEY and not os.environ.get('OPENAI_API_KEY'):
                        os.environ['OPENAI_API_KEY'] = Config.LLM_API_KEY
                    if Config.LLM_BASE_URL and not os.environ.get('OPENAI_BASE_URL'):
                        os.environ['OPENAI_BASE_URL'] = Config.LLM_BASE_URL
                    llm_client = None  # let Graphiti default to OpenAIClient
                    cross_encoder = None  # let Graphiti default
                    max_coroutines = None
                    logger.info("[GraphitiGraphProvider] api_key mode: using default OpenAIClient")

                # ---------------------------------------------------------------
                # Embedder selection
                # ---------------------------------------------------------------
                # Strategy:
                #   1. In Codex mode, try EMBEDDER_API_KEY (a separate key for
                #      embeddings only, if the user has one). Falls back to
                #      LocalHashEmbedder so the graph build succeeds end-to-end
                #      without any external embedding API.
                #   2. In api_key mode, bridge LLM_API_KEY → OPENAI_API_KEY
                #      and let Graphiti use its default OpenAIEmbedder.
                #
                # NOTE: LocalHashEmbedder produces deterministic vector embeddings
                # from text hashes (1024-d, L2-normalised).  Entity extraction and
                # edge creation work fully; semantic nearest-neighbour search will
                # not be meaningful but the graph is built and queryable via Cypher.
                # ---------------------------------------------------------------
                from graphiti_core.embedder import OpenAIEmbedder
                from graphiti_core.embedder.openai import OpenAIEmbedderConfig
                from .graphiti_codex_llm_client import LocalHashEmbedder

                # Dedicated embedder key takes precedence (allows upgrading embeddings
                # independently of the graph LLM backend)
                embed_api_key = os.environ.get("EMBEDDER_API_KEY")

                if Config.MODELING_BACKEND == "codex":
                    if embed_api_key:
                        embedder = OpenAIEmbedder(
                            config=OpenAIEmbedderConfig(
                                api_key=embed_api_key,
                                base_url="https://api.openai.com/v1",
                            )
                        )
                        logger.info(
                            "[GraphitiGraphProvider] Codex mode embedder: "
                            "OpenAIEmbedder with EMBEDDER_API_KEY"
                        )
                    else:
                        embedder = LocalHashEmbedder()
                        logger.info(
                            "[GraphitiGraphProvider] Codex mode embedder: "
                            "LocalHashEmbedder (deterministic hash vectors, no API key needed). "
                            "Set EMBEDDER_API_KEY to upgrade to semantic embeddings."
                        )
                else:
                    # api_key mode — bridge LLM_API_KEY
                    if Config.LLM_API_KEY and not os.environ.get('OPENAI_API_KEY'):
                        os.environ['OPENAI_API_KEY'] = Config.LLM_API_KEY
                    if Config.LLM_BASE_URL and not os.environ.get('OPENAI_BASE_URL'):
                        os.environ['OPENAI_BASE_URL'] = Config.LLM_BASE_URL
                    embedder = None  # Graphiti defaults to OpenAIEmbedder via env
                    logger.info(
                        "[GraphitiGraphProvider] api_key mode embedder: "
                        "OpenAIEmbedder (via OPENAI_API_KEY)"
                    )

                # ---------------------------------------------------------------
                # Build Graphiti client
                # ---------------------------------------------------------------
                kwargs: dict = dict(
                    uri=self._neo4j_uri,
                    user=self._neo4j_user,
                    password=self._neo4j_password,
                )
                if llm_client is not None:
                    kwargs["llm_client"] = llm_client
                if embedder is not None:
                    kwargs["embedder"] = embedder
                if cross_encoder is not None:
                    kwargs["cross_encoder"] = cross_encoder
                if max_coroutines is not None:
                    kwargs["max_coroutines"] = max_coroutines

                # CRITICAL: Graphiti (and its Neo4j AsyncGraphDatabase driver)
                # must be constructed ON the dedicated event loop thread.
                # If constructed on the Flask worker thread, the Neo4j driver's
                # internal connection pool binds to the wrong loop, causing
                # "Future attached to a different loop" on every subsequent
                # add_episode() call.
                async def _init_client():
                    client = Graphiti(**kwargs)
                    await client.build_indices_and_constraints()
                    return client

                self._client = _run_async(_init_client())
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

    # Backoff delays (seconds) for successive retry attempts on rate-limit errors.
    # Conservative defaults; GraphitiCodexLLMClient adds its own inner backoff
    # on top of these outer per-chunk retries.
    _RATE_LIMIT_BACKOFF = [15, 30, 60, 120, 180]

    @staticmethod
    def _is_rate_limit_error(exc: Exception) -> bool:
        """Return True when *exc* looks like a provider rate-limit response."""
        msg = str(exc).lower()
        return (
            "rate limit" in msg
            or "ratelimit" in msg
            or "429" in msg
            or "too many requests" in msg
            or "quota" in msg
        )

    # ------------------------------------------------------------------
    # Checkpoint helpers
    # ------------------------------------------------------------------

    def _checkpoint_path(self, graph_id: str) -> str:
        """Return the path to this graph's chunk-progress checkpoint file."""
        import os
        chk_dir = os.path.normpath(_CHECKPOINT_DIR)
        os.makedirs(chk_dir, exist_ok=True)
        return os.path.join(chk_dir, f"{graph_id}_progress.json")

    def _load_checkpoint(self, graph_id: str) -> dict:
        """Load checkpoint dict for *graph_id*; returns empty dict if none."""
        path = self._checkpoint_path(graph_id)
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def _save_checkpoint(self, graph_id: str, data: dict) -> None:
        """Persist checkpoint data for *graph_id*."""
        path = self._checkpoint_path(graph_id)
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)
        except Exception as exc:
            logger.warning(f"[checkpoint] Failed to save checkpoint for {graph_id}: {exc}")

    def _delete_checkpoint(self, graph_id: str) -> None:
        """Remove the checkpoint file after successful completion."""
        path = self._checkpoint_path(graph_id)
        try:
            import os as _os
            _os.remove(path)
        except FileNotFoundError:
            pass
        except Exception as exc:
            logger.debug(f"[checkpoint] Could not delete checkpoint {path}: {exc}")

    # ------------------------------------------------------------------
    # add_text_batches — with checkpoint/resume + robust rate-limit retry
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

        Checkpoint / Resume
        -------------------
        Progress is persisted after each successful chunk so that a
        restart (e.g. after process kill due to long-running build) can
        skip already-completed chunks rather than starting from scratch.
        The checkpoint is deleted on clean completion.

        Rate-limit handling (two-layer)
        --------------------------------
        Layer 1 (inner) — GraphitiCodexLLMClient handles per-LLM-call
          backoff with up to 10 retries and jitter.

        Layer 2 (outer, here) — per-chunk exponential back-off across
          _RATE_LIMIT_BACKOFF entries before marking a chunk failed.

        If the overall failure rate exceeds 50 % after retries a
        ``RuntimeError`` is raised so the build task is marked FAILED
        rather than silently succeeding with 0 nodes/edges.

        Inter-chunk pacing
        ------------------
        In Codex mode a CODEX_INTER_CHUNK_DELAY_SECS (default 5 s) sleep
        is inserted between chunks to avoid burst rate-limits from the
        many LLM calls each chunk triggers internally.
        """
        from ..config import Config

        client = self._get_client()
        entity_types = self._build_entity_types(graph_id)

        # Inter-chunk pacing (Codex only — API-key mode can go faster)
        inter_chunk_delay = (
            float(os.environ.get("CODEX_INTER_CHUNK_DELAY_SECS", "5"))
            if Config.MODELING_BACKEND == "codex"
            else 0.0
        )

        # Load checkpoint (may contain previously completed chunk indices)
        checkpoint = self._load_checkpoint(graph_id)
        completed_set: set = set(checkpoint.get("completed_indices", []))
        saved_ids: dict = checkpoint.get("episode_ids", {})  # str(index) → ep_uuid

        episode_ids: List[str] = []
        failed_chunks: List[int] = []
        total = len(chunks)
        max_retries = len(self._RATE_LIMIT_BACKOFF)

        # Restore already-completed ids in order
        for i in range(total):
            if i in completed_set:
                episode_ids.append(saved_ids.get(str(i), ""))

        for i, chunk in enumerate(chunks):
            # Skip already-completed chunks (resume support)
            if i in completed_set:
                if progress_callback:
                    progress_callback(
                        f"Chunk {i + 1}/{total} already completed (resuming)…",
                        (i + 1) / total,
                    )
                continue

            ep_name = f"{graph_id}_chunk_{i:04d}"

            if progress_callback:
                progress_callback(
                    f"Adding chunk {i + 1}/{total} to local graph…",
                    i / total,
                )

            last_exc: Optional[Exception] = None
            succeeded = False

            for attempt in range(max_retries + 1):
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
                    ep_uuid_val = str(
                        getattr(getattr(result, "episode", None), "uuid", None) or ""
                    )
                    episode_ids.append(ep_uuid_val)
                    logger.info(
                        f"[chunk {i + 1}/{total}] Added episode {ep_name} "
                        f"({len(chunk)} chars) → {ep_uuid_val or '(no uuid)'}"
                    )
                    succeeded = True

                    # Persist checkpoint
                    completed_set.add(i)
                    saved_ids[str(i)] = ep_uuid_val
                    self._save_checkpoint(graph_id, {
                        "completed_indices": list(completed_set),
                        "episode_ids": saved_ids,
                        "total": total,
                        "graph_id": graph_id,
                    })
                    break

                except Exception as exc:
                    last_exc = exc
                    if self._is_rate_limit_error(exc) and attempt < max_retries:
                        delay = self._RATE_LIMIT_BACKOFF[attempt]
                        logger.warning(
                            f"[chunk {i + 1}/{total}] Rate limit hit (attempt "
                            f"{attempt + 1}/{max_retries + 1}). Retrying in {delay}s… — {exc}"
                        )
                        if progress_callback:
                            progress_callback(
                                f"Rate limit — chunk {i + 1}/{total}. "
                                f"Waiting {delay}s (retry {attempt + 1}/{max_retries})…",
                                i / total,
                            )
                        time.sleep(delay)
                    else:
                        # Non-rate-limit error, or exhausted outer retries
                        logger.warning(
                            f"[chunk {i + 1}/{total}] Failed after {attempt + 1} attempt(s): {exc}"
                        )
                        break

            if not succeeded:
                failed_chunks.append(i)

            # Inter-chunk pacing (even on failure, to avoid hammering the endpoint)
            if inter_chunk_delay > 0 and i < total - 1:
                time.sleep(inter_chunk_delay)

        # ------------------------------------------------------------------
        # Failure-rate guard: surface honest result to the caller.
        # ------------------------------------------------------------------
        pending = total - len(completed_set)  # chunks still outstanding
        failed_count = len(failed_chunks)
        successful_count = len(completed_set)
        failure_rate = failed_count / total if total > 0 else 0.0

        if failure_rate > 0.5:
            raise RuntimeError(
                f"Ingestion aborted: {failed_count}/{total} chunks failed after "
                f"retries ({failure_rate:.0%} failure rate > 50 % threshold). "
                f"Last error: {last_exc}. "
                f"Failed chunk indices: {failed_chunks}. "
                f"Checkpoint saved — restart to resume from chunk {min(failed_chunks, default=0)}."
            )

        if failed_chunks:
            logger.warning(
                f"Partial ingestion for graph {graph_id}: "
                f"{failed_count}/{total} chunks failed — "
                f"failed indices: {failed_chunks}"
            )
        else:
            # All done — clean up checkpoint
            self._delete_checkpoint(graph_id)

        if progress_callback:
            progress = f"Ingested {successful_count}/{total} chunks"
            if failed_chunks:
                progress += f" ({failed_count} failed)"
            progress_callback(progress, 1.0)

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
