"""
Local Entity Reader — Graphiti + Neo4j
========================================
Drop-in alternative to ZepEntityReader for local (non-Zep) mode.

Implements the same public interface:
    - get_all_nodes(graph_id)
    - get_all_edges(graph_id)
    - filter_defined_entities(graph_id, defined_entity_types, enrich_with_edges)
    - get_entity_with_context(graph_id, entity_uuid)
    - get_entities_by_type(graph_id, entity_type, enrich_with_edges)

All data is fetched from the local Neo4j instance via graphiti-core.

AGPL-3.0 — see repository root LICENSE
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from ..utils.logger import get_logger
from .graphiti_graph_provider import GraphitiGraphProvider
from .zep_entity_reader import EntityNode, FilteredEntities

logger = get_logger("mirofish.graphiti_entity_reader")


class GraphitiEntityReader:
    """
    Read entities and edges from a local Graphiti / Neo4j graph.

    The public API is identical to ZepEntityReader so existing callers
    only need to swap the class they instantiate.
    """

    def __init__(self):
        self._provider = GraphitiGraphProvider()

    # ------------------------------------------------------------------
    # Raw node / edge access
    # ------------------------------------------------------------------

    def get_all_nodes(self, graph_id: str) -> List[Dict[str, Any]]:
        return self._provider.get_all_nodes(graph_id)

    def get_all_edges(self, graph_id: str) -> List[Dict[str, Any]]:
        return self._provider.get_all_edges(graph_id)

    # ------------------------------------------------------------------
    # Entity filtering (mirrors ZepEntityReader.filter_defined_entities)
    # ------------------------------------------------------------------

    def filter_defined_entities(
        self,
        graph_id: str,
        defined_entity_types: Optional[List[str]] = None,
        enrich_with_edges: bool = True,
    ) -> FilteredEntities:
        """
        Return FilteredEntities for the requested graph_id.

        In Graphiti, entity-type labels are stored in EntityNode.labels
        (same convention as Zep).  Any label that is not one of the
        generic Graphiti internal labels ("Entity", "Community",
        "Episodic", "Node") is treated as a domain entity type.
        """
        SKIP_LABELS = {"Entity", "Community", "Episodic", "Node", "EpisodicNode"}

        all_nodes = self.get_all_nodes(graph_id)
        all_edges = self.get_all_edges(graph_id) if enrich_with_edges else []

        node_map: Dict[str, Dict[str, Any]] = {n["uuid"]: n for n in all_nodes}

        total_count = len(all_nodes)
        filtered_entities: List[EntityNode] = []
        entity_types_found: Set[str] = set()

        for node in all_nodes:
            labels = node.get("labels", [])
            custom_labels = [lbl for lbl in labels if lbl not in SKIP_LABELS]

            if not custom_labels:
                continue  # Generic entity — skip

            if defined_entity_types:
                matching = [lbl for lbl in custom_labels if lbl in defined_entity_types]
                if not matching:
                    continue
                entity_type = matching[0]
            else:
                entity_type = custom_labels[0]

            entity_types_found.add(entity_type)

            entity = EntityNode(
                uuid=node["uuid"],
                name=node["name"],
                labels=labels,
                summary=node.get("summary", ""),
                attributes=node.get("attributes", {}),
            )

            if enrich_with_edges:
                related_edges: List[Dict[str, Any]] = []
                related_node_uuids: Set[str] = set()

                for edge in all_edges:
                    src = edge.get("source_node_uuid", "")
                    tgt = edge.get("target_node_uuid", "")
                    if src == node["uuid"]:
                        related_edges.append(
                            {
                                "direction": "outgoing",
                                "edge_name": edge.get("name", ""),
                                "fact": edge.get("fact", ""),
                                "target_node_uuid": tgt,
                            }
                        )
                        related_node_uuids.add(tgt)
                    elif tgt == node["uuid"]:
                        related_edges.append(
                            {
                                "direction": "incoming",
                                "edge_name": edge.get("name", ""),
                                "fact": edge.get("fact", ""),
                                "source_node_uuid": src,
                            }
                        )
                        related_node_uuids.add(src)

                entity.related_edges = related_edges
                entity.related_nodes = [
                    {
                        "uuid": node_map[uid]["uuid"],
                        "name": node_map[uid]["name"],
                        "labels": node_map[uid]["labels"],
                        "summary": node_map[uid].get("summary", ""),
                    }
                    for uid in related_node_uuids
                    if uid in node_map
                ]

            filtered_entities.append(entity)

        logger.info(
            f"filter_defined_entities: graph={graph_id}, "
            f"total={total_count}, matched={len(filtered_entities)}, "
            f"types={entity_types_found}"
        )

        return FilteredEntities(
            entities=filtered_entities,
            entity_types=entity_types_found,
            total_count=total_count,
            filtered_count=len(filtered_entities),
        )

    # ------------------------------------------------------------------
    # Single-entity lookup
    # ------------------------------------------------------------------

    def get_entity_with_context(
        self,
        graph_id: str,
        entity_uuid: str,
    ) -> Optional[EntityNode]:
        """Retrieve a single entity with its edges and related nodes."""
        all_nodes = self.get_all_nodes(graph_id)
        node_map = {n["uuid"]: n for n in all_nodes}
        target = node_map.get(entity_uuid)
        if not target:
            return None

        all_edges = self.get_all_edges(graph_id)

        related_edges: List[Dict[str, Any]] = []
        related_node_uuids: set = set()

        for edge in all_edges:
            src = edge.get("source_node_uuid", "")
            tgt = edge.get("target_node_uuid", "")
            if src == entity_uuid:
                related_edges.append(
                    {
                        "direction": "outgoing",
                        "edge_name": edge.get("name", ""),
                        "fact": edge.get("fact", ""),
                        "target_node_uuid": tgt,
                    }
                )
                related_node_uuids.add(tgt)
            elif tgt == entity_uuid:
                related_edges.append(
                    {
                        "direction": "incoming",
                        "edge_name": edge.get("name", ""),
                        "fact": edge.get("fact", ""),
                        "source_node_uuid": src,
                    }
                )
                related_node_uuids.add(src)

        return EntityNode(
            uuid=target["uuid"],
            name=target["name"],
            labels=target.get("labels", []),
            summary=target.get("summary", ""),
            attributes=target.get("attributes", {}),
            related_edges=related_edges,
            related_nodes=[
                {
                    "uuid": node_map[uid]["uuid"],
                    "name": node_map[uid]["name"],
                    "labels": node_map[uid]["labels"],
                    "summary": node_map[uid].get("summary", ""),
                }
                for uid in related_node_uuids
                if uid in node_map
            ],
        )

    def get_entities_by_type(
        self,
        graph_id: str,
        entity_type: str,
        enrich_with_edges: bool = True,
    ) -> List[EntityNode]:
        """Return all entities of the given type."""
        result = self.filter_defined_entities(
            graph_id=graph_id,
            defined_entity_types=[entity_type],
            enrich_with_edges=enrich_with_edges,
        )
        return result.entities
