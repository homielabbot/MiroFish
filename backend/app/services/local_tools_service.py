"""
Local Tools Service — Graph search backed by Graphiti + Neo4j
==============================================================
Drop-in replacement for ZepToolsService when GRAPH_PROVIDER=local.

Overrides only the four core data-access methods so that all higher-level
operations (insight_forge, panorama_search, quick_search, interview_agents,
etc.) transparently use local Neo4j data instead of Zep Cloud.

AGPL-3.0 — see repository root LICENSE
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..utils.logger import get_logger
from ..utils.llm_client import LLMClient
from .zep_tools import ZepToolsService, NodeInfo, EdgeInfo, SearchResult

logger = get_logger("mirofish.local_tools_service")


class LocalToolsService(ZepToolsService):
    """
    Graph search service backed by a local Graphiti / Neo4j instance.

    Inherits all higher-level tools (insight_forge, panorama_search,
    quick_search, interview_agents, get_simulation_context, etc.) from
    ZepToolsService.  Only the four primitive data-access methods that
    interact directly with the graph storage are overridden:

        get_all_nodes     — reads from Neo4j via GraphitiGraphProvider
        get_all_edges     — reads from Neo4j via GraphitiGraphProvider
        search_graph      — falls straight through to _local_search
        get_node_detail   — queries Neo4j by UUID

    No ZEP_API_KEY is required.
    """

    # ------------------------------------------------------------------ #
    # Construction
    # ------------------------------------------------------------------ #

    def __init__(self, llm_client: Optional[LLMClient] = None):
        # Deliberately bypass ZepToolsService.__init__ so we don't
        # try to connect to Zep Cloud or require ZEP_API_KEY.
        from .graphiti_graph_provider import GraphitiGraphProvider

        self._provider = GraphitiGraphProvider()
        self._llm_client = llm_client

        # These attributes exist in the parent but are unused in local mode.
        # Set them to None so any accidental parent call fails loudly.
        self.api_key = None
        self.client = None

        logger.info("LocalToolsService initialised (local Neo4j / Graphiti mode)")

    # ------------------------------------------------------------------ #
    # Core data-access overrides
    # ------------------------------------------------------------------ #

    def get_all_nodes(self, graph_id: str) -> List[NodeInfo]:
        """Fetch all entity nodes for graph_id from Neo4j."""
        raw_nodes = self._provider.get_all_nodes(graph_id)
        result: List[NodeInfo] = []
        for n in raw_nodes:
            result.append(
                NodeInfo(
                    uuid=n.get("uuid", ""),
                    name=n.get("name", ""),
                    labels=list(n.get("labels", [])),
                    summary=n.get("summary", ""),
                    attributes=dict(n.get("attributes", {})),
                )
            )
        logger.info(f"LocalToolsService.get_all_nodes: {len(result)} nodes for {graph_id}")
        return result

    def get_all_edges(
        self, graph_id: str, include_temporal: bool = True
    ) -> List[EdgeInfo]:
        """Fetch all entity edges for graph_id from Neo4j."""
        raw_edges = self._provider.get_all_edges(graph_id)
        result: List[EdgeInfo] = []
        for e in raw_edges:
            edge = EdgeInfo(
                uuid=e.get("uuid", ""),
                name=e.get("name", ""),
                fact=e.get("fact", ""),
                source_node_uuid=e.get("source_node_uuid", ""),
                target_node_uuid=e.get("target_node_uuid", ""),
            )
            if include_temporal:
                edge.created_at = e.get("created_at")
                edge.valid_at = e.get("valid_at")
                edge.invalid_at = e.get("invalid_at")
                # Graphiti uses invalid_at rather than expired_at for invalidated edges;
                # map it so is_expired / is_invalid properties work as expected.
                edge.expired_at = e.get("expired_at") or e.get("invalid_at")
            result.append(edge)
        logger.info(f"LocalToolsService.get_all_edges: {len(result)} edges for {graph_id}")
        return result

    def search_graph(
        self,
        graph_id: str,
        query: str,
        limit: int = 10,
        scope: str = "edges",
    ) -> SearchResult:
        """
        Search the local graph using keyword matching.

        In local mode there is no Zep semantic-search API, so we go
        straight to the keyword-based _local_search fallback that already
        exists in the parent class.
        """
        logger.info(f"LocalToolsService.search_graph: query={query[:50]!r}")
        return self._local_search(graph_id, query, limit, scope)

    def get_node_detail(self, node_uuid: str) -> Optional[NodeInfo]:
        """Look up a single node by UUID directly in Neo4j."""
        if not node_uuid:
            return None
        try:
            # Ensure the async Graphiti client (and schema) is ready
            self._provider._get_client()
            drv = self._provider._get_sync_driver()
            with drv.session() as session:
                rec = session.run(
                    """
                    MATCH (n:Entity {uuid: $uuid})
                    RETURN
                        n.uuid       AS uuid,
                        n.name       AS name,
                        labels(n)    AS labels,
                        n.summary    AS summary,
                        properties(n) AS attributes
                    LIMIT 1
                    """,
                    uuid=node_uuid,
                ).single()
            if rec is None:
                return None
            INTERNAL_PROPS = {
                "uuid", "name", "group_id", "created_at", "summary", "name_embedding"
            }
            raw_attrs = dict(rec["attributes"] or {})
            clean_attrs = {k: v for k, v in raw_attrs.items() if k not in INTERNAL_PROPS}
            return NodeInfo(
                uuid=str(rec["uuid"] or ""),
                name=rec["name"] or "",
                labels=list(rec["labels"] or []),
                summary=rec["summary"] or "",
                attributes=clean_attrs,
            )
        except Exception as exc:
            logger.warning(
                f"LocalToolsService.get_node_detail({node_uuid[:8]}…) failed: {exc}"
            )
            return None
