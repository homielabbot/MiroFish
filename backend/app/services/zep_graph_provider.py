"""
Zep Cloud Graph Provider
==========================
Thin GraphProvider wrapper around the existing GraphBuilderService.
This allows graph_factory.get_graph_provider() to return a uniform
GraphProvider regardless of whether Zep or local mode is active.

AGPL-3.0 — see repository root LICENSE
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from ..config import Config
from ..utils.logger import get_logger
from .graph_provider import GraphProvider

logger = get_logger("mirofish.zep_graph_provider")


class ZepGraphProvider(GraphProvider):
    """Delegates all operations to the existing GraphBuilderService."""

    def __init__(self, api_key: Optional[str] = None):
        self._api_key = api_key or Config.ZEP_API_KEY
        self._service = None  # lazy

    def _svc(self):
        if self._service is None:
            from .graph_builder import GraphBuilderService
            self._service = GraphBuilderService(api_key=self._api_key)
        return self._service

    def create_graph(self, name: str) -> str:
        return self._svc().create_graph(name)

    def delete_graph(self, graph_id: str) -> None:
        self._svc().delete_graph(graph_id)

    def set_ontology(self, graph_id: str, ontology: Dict[str, Any]) -> None:
        self._svc().set_ontology(graph_id, ontology)

    def add_text_batches(
        self,
        graph_id: str,
        chunks: List[str],
        batch_size: int = 3,
        progress_callback: Optional[Callable[[str, float], None]] = None,
    ) -> List[str]:
        return self._svc().add_text_batches(graph_id, chunks, batch_size, progress_callback)

    def wait_for_processing(
        self,
        episode_ids: List[str],
        progress_callback: Optional[Callable[[str, float], None]] = None,
        timeout: int = 600,
    ) -> None:
        self._svc()._wait_for_episodes(episode_ids, progress_callback, timeout)

    def get_graph_data(self, graph_id: str) -> Dict[str, Any]:
        return self._svc().get_graph_data(graph_id)

    def get_all_nodes(self, graph_id: str) -> List[Dict[str, Any]]:
        from ..utils.zep_paging import fetch_all_nodes
        from zep_cloud.client import Zep
        client = Zep(api_key=self._api_key)
        nodes = fetch_all_nodes(client, graph_id)
        return [
            {
                "uuid": getattr(n, "uuid_", None) or getattr(n, "uuid", ""),
                "name": n.name or "",
                "labels": n.labels or [],
                "summary": n.summary or "",
                "attributes": n.attributes or {},
            }
            for n in nodes
        ]

    def get_all_edges(self, graph_id: str) -> List[Dict[str, Any]]:
        from ..utils.zep_paging import fetch_all_edges
        from zep_cloud.client import Zep
        client = Zep(api_key=self._api_key)
        edges = fetch_all_edges(client, graph_id)
        return [
            {
                "uuid": getattr(e, "uuid_", None) or getattr(e, "uuid", ""),
                "name": e.name or "",
                "fact": e.fact or "",
                "source_node_uuid": e.source_node_uuid,
                "target_node_uuid": e.target_node_uuid,
                "attributes": e.attributes or {},
            }
            for e in edges
        ]
