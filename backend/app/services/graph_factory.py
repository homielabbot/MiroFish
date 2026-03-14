"""
Graph Provider & Entity Reader Factory
========================================
Returns the correct provider / reader based on the GRAPH_PROVIDER env var.

    GRAPH_PROVIDER=zep   (default) → Zep Cloud  (existing behaviour)
    GRAPH_PROVIDER=local           → Graphiti + local Neo4j

Usage:
    from .graph_factory import get_graph_provider, get_entity_reader

    provider = get_graph_provider()
    reader   = get_entity_reader()

AGPL-3.0 — see repository root LICENSE
"""

from __future__ import annotations

import os
from typing import Union

from ..utils.logger import get_logger

logger = get_logger("mirofish.graph_factory")

# Lazy imports to avoid circular dependencies and import-time side-effects
_PROVIDER_CACHE = None
_READER_CACHE = None


def _graph_provider_name() -> str:
    return os.environ.get("GRAPH_PROVIDER", "zep").strip().lower()


def is_local_mode() -> bool:
    """Return True when running in local (non-Zep) mode."""
    return _graph_provider_name() == "local"


def get_graph_provider():
    """
    Return a GraphProvider instance appropriate for the configured backend.

    In "zep" mode the caller should still use GraphBuilderService directly
    (backward compat).  This factory is primarily used by api/graph.py to
    avoid duplicating the provider-selection logic.
    """
    global _PROVIDER_CACHE
    if _PROVIDER_CACHE is not None:
        return _PROVIDER_CACHE

    mode = _graph_provider_name()

    if mode == "local":
        logger.info("Graph provider: local (Graphiti + Neo4j)")
        from .graphiti_graph_provider import GraphitiGraphProvider
        _PROVIDER_CACHE = GraphitiGraphProvider()
    else:
        logger.info("Graph provider: zep (Zep Cloud)")
        # Return a thin wrapper that delegates to GraphBuilderService
        from .zep_graph_provider import ZepGraphProvider
        _PROVIDER_CACHE = ZepGraphProvider()

    return _PROVIDER_CACHE


def get_entity_reader():
    """
    Return an entity reader compatible with the active graph backend.

    Both ZepEntityReader and GraphitiEntityReader expose the same public API.
    """
    global _READER_CACHE
    if _READER_CACHE is not None:
        return _READER_CACHE

    mode = _graph_provider_name()

    if mode == "local":
        logger.info("Entity reader: local (Graphiti + Neo4j)")
        from .graphiti_entity_reader import GraphitiEntityReader
        _READER_CACHE = GraphitiEntityReader()
    else:
        logger.info("Entity reader: zep (Zep Cloud)")
        from .zep_entity_reader import ZepEntityReader
        _READER_CACHE = ZepEntityReader()

    return _READER_CACHE
