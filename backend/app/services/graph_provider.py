"""
Graph Provider Abstraction Layer
=================================
Defines the GraphProvider protocol that both the Zep Cloud backend
and the local Graphiti+Neo4j backend implement.

Set the environment variable  GRAPH_PROVIDER=local  to use the local
Graphiti adapter instead of Zep Cloud.  The default is "zep" so that
existing deployments are unaffected.

AGPL-3.0 — see repository root LICENSE
"""

from __future__ import annotations

import abc
from typing import Any, Dict, List, Optional, Callable


class GraphProvider(abc.ABC):
    """
    Minimal protocol for graph-build and graph-read operations.

    Both the Zep Cloud adapter and the local Graphiti adapter
    implement this interface, allowing the API layer to stay
    provider-agnostic.
    """

    # ------------------------------------------------------------------ #
    #  Graph lifecycle                                                     #
    # ------------------------------------------------------------------ #

    @abc.abstractmethod
    def create_graph(self, name: str) -> str:
        """Create (or initialise) a graph partition and return its ID."""

    @abc.abstractmethod
    def delete_graph(self, graph_id: str) -> None:
        """Remove a graph partition and all its data."""

    # ------------------------------------------------------------------ #
    #  Ontology                                                            #
    # ------------------------------------------------------------------ #

    @abc.abstractmethod
    def set_ontology(self, graph_id: str, ontology: Dict[str, Any]) -> None:
        """
        Apply an ontology definition to the graph.

        The *ontology* dict has the shape produced by OntologyGenerator:
            {
                "entity_types": [ {"name": ..., "description": ..., "attributes": [...]} ],
                "edge_types":   [ {"name": ..., "description": ..., "source_targets": [...]} ],
            }
        """

    # ------------------------------------------------------------------ #
    #  Ingestion                                                           #
    # ------------------------------------------------------------------ #

    @abc.abstractmethod
    def add_text_batches(
        self,
        graph_id: str,
        chunks: List[str],
        batch_size: int = 3,
        progress_callback: Optional[Callable[[str, float], None]] = None,
    ) -> List[str]:
        """
        Ingest text chunks into the graph.

        Returns a list of episode identifiers (provider-specific).
        """

    @abc.abstractmethod
    def wait_for_processing(
        self,
        episode_ids: List[str],
        progress_callback: Optional[Callable[[str, float], None]] = None,
        timeout: int = 600,
    ) -> None:
        """Block until the provider has finished processing all episodes."""

    # ------------------------------------------------------------------ #
    #  Graph read                                                          #
    # ------------------------------------------------------------------ #

    @abc.abstractmethod
    def get_graph_data(self, graph_id: str) -> Dict[str, Any]:
        """
        Return full graph data:
            {
                "graph_id": str,
                "nodes": [...],
                "edges": [...],
                "node_count": int,
                "edge_count": int,
            }
        """

    @abc.abstractmethod
    def get_all_nodes(self, graph_id: str) -> List[Dict[str, Any]]:
        """Return raw node list for the graph."""

    @abc.abstractmethod
    def get_all_edges(self, graph_id: str) -> List[Dict[str, Any]]:
        """Return raw edge list for the graph."""
