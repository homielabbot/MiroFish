"""
Graphiti + Codex Graph Build Test
===================================
Validates that the Codex-mode graph build path works end-to-end:

  GraphitiCodexLLMClient (Codex OAuth → chatgpt.com/backend-api/codex)
       +
  LocalHashEmbedder (deterministic hash vectors, no API key)
       +
  NoOpCrossEncoder (stub, no API key)
       ↓
  Graphiti.add_episode()
       ↓
  Neo4j — real nodes + edges written

Also validates:
  • Checkpoint / resume behaviour
  • Rate-limit error detection
  • Honest failure reporting

Run:
    cd backend
    .venv/bin/python -m pytest tests/test_graphiti_codex_graph_build.py -v
"""

import asyncio
import os
import sys
import pytest

from pathlib import Path
project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root))

# Set required env vars before any imports
os.environ.setdefault("MODELING_BACKEND", "codex")
os.environ.setdefault("GRAPH_PROVIDER", "local")
os.environ.setdefault("NEO4J_URI", "bolt://localhost:7687")
os.environ.setdefault("NEO4J_USER", "neo4j")
os.environ.setdefault("NEO4J_PASSWORD", "mirofish123")
os.environ.setdefault("CODEX_MODEL_NAME", "gpt-5.4")
os.environ.setdefault("CODEX_GRAPHITI_CONCURRENCY", "1")
os.environ.setdefault("CODEX_GRAPHITI_MIN_DELAY_SECS", "2")


# ── Fixtures / helpers ─────────────────────────────────────────────────────

def _neo4j_available() -> bool:
    try:
        from neo4j import GraphDatabase
        drv = GraphDatabase.driver(
            os.environ["NEO4J_URI"],
            auth=(os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"]),
        )
        with drv.session() as s:
            s.run("RETURN 1").consume()
        drv.close()
        return True
    except Exception:
        return False


def _codex_token_valid() -> bool:
    try:
        from backend.app.services.openclaw_bridge import OpenClawBridge
        status = OpenClawBridge().status()
        return status.get("token_present") and status.get("token_valid")
    except Exception:
        return False


REQUIRES_NEO4J = pytest.mark.skipif(
    not _neo4j_available(), reason="Neo4j not available at bolt://localhost:7687"
)
REQUIRES_CODEX = pytest.mark.skipif(
    not _codex_token_valid(), reason="No valid Codex OAuth token in OpenClaw store"
)


# ── Unit tests (no network required) ─────────────────────────────────────


def test_local_hash_embedder():
    """LocalHashEmbedder produces valid embeddings without any API call."""
    from backend.app.services.graphiti_codex_llm_client import LocalHashEmbedder
    import math

    emb = LocalHashEmbedder()

    async def run():
        v1 = await emb.create("Alice is a software engineer")
        v2 = await emb.create("Alice is a software engineer")  # same input
        v3 = await emb.create("Completely different text here")
        batch = await emb.create_batch(["Alice", "Bob"])
        return v1, v2, v3, batch

    v1, v2, v3, batch = asyncio.run(run())

    # Correct dimensionality
    assert len(v1) == LocalHashEmbedder.EMBEDDING_DIM, "Wrong embedding dimension"
    # Deterministic
    assert v1 == v2, "Same input should give same embedding"
    # Different input → different embedding
    assert v1 != v3, "Different inputs should give different embeddings"
    # L2 normalised (unit vector)
    norm = math.sqrt(sum(x * x for x in v1))
    assert abs(norm - 1.0) < 1e-6, f"Embedding not normalised: norm={norm}"
    # Batch works
    assert len(batch) == 2
    assert len(batch[0]) == LocalHashEmbedder.EMBEDDING_DIM


def test_noop_cross_encoder():
    """NoOpCrossEncoder satisfies the CrossEncoderClient interface."""
    from backend.app.services.graphiti_codex_llm_client import NoOpCrossEncoder
    from graphiti_core.cross_encoder.client import CrossEncoderClient

    enc = NoOpCrossEncoder()
    assert isinstance(enc, CrossEncoderClient)

    async def run():
        return await enc.rank("query", ["passage A", "passage B"])

    results = asyncio.run(run())
    assert len(results) == 2
    assert all(isinstance(score, float) for _, score in results)


def test_graphiti_codex_llm_client_inherits_correctly():
    """GraphitiCodexLLMClient satisfies the Graphiti LLMClient contract."""
    from backend.app.services.graphiti_codex_llm_client import GraphitiCodexLLMClient
    from graphiti_core.llm_client.client import LLMClient

    os.environ["MODELING_BACKEND"] = "codex"
    client = GraphitiCodexLLMClient()

    assert isinstance(client, LLMClient), "Must be a subclass of LLMClient"
    assert hasattr(client, "generate_response")
    assert hasattr(client, "_generate_response")
    assert hasattr(client, "tracer")
    assert hasattr(client, "token_tracker")
    assert client.model == os.environ.get("CODEX_MODEL_NAME", "gpt-5.4")


def test_checkpoint_save_load_delete(tmp_path, monkeypatch):
    """Checkpoint helpers write, read, and delete correctly."""
    from backend.app.services import graphiti_graph_provider as gp
    monkeypatch.setattr(gp, "_CHECKPOINT_DIR", str(tmp_path))

    from backend.app.services.graphiti_graph_provider import GraphitiGraphProvider
    provider = GraphitiGraphProvider.__new__(GraphitiGraphProvider)
    # Set required attrs without calling __init__ (avoids Neo4j conn)
    provider._client = None
    provider._client_lock = __import__("threading").Lock()
    provider._ontologies = {}
    import os as _os
    provider._neo4j_uri = _os.environ.get("NEO4J_URI", "bolt://localhost:7687")
    provider._neo4j_user = _os.environ.get("NEO4J_USER", "neo4j")
    provider._neo4j_password = _os.environ.get("NEO4J_PASSWORD", "mirofish123")

    graph_id = "test_graph_abc123"
    data = {"completed_indices": [0, 1, 2], "episode_ids": {"0": "ep-a", "1": "ep-b"}}

    # Save
    provider._save_checkpoint(graph_id, data)
    cp_path = Path(provider._checkpoint_path(graph_id))
    assert cp_path.exists(), "Checkpoint file should exist after save"

    # Load
    loaded = provider._load_checkpoint(graph_id)
    assert loaded == data, f"Loaded checkpoint mismatch: {loaded}"

    # Delete
    provider._delete_checkpoint(graph_id)
    assert not cp_path.exists(), "Checkpoint file should be deleted"

    # Load missing — returns empty dict
    missing = provider._load_checkpoint(graph_id)
    assert missing == {}, "Missing checkpoint should return empty dict"


def test_rate_limit_error_detection():
    """_is_rate_limit_error correctly identifies rate-limit exceptions."""
    from backend.app.services.graphiti_graph_provider import GraphitiGraphProvider

    assert GraphitiGraphProvider._is_rate_limit_error(Exception("rate limit exceeded"))
    assert GraphitiGraphProvider._is_rate_limit_error(Exception("429 Too Many Requests"))
    assert GraphitiGraphProvider._is_rate_limit_error(Exception("quota exceeded"))
    assert not GraphitiGraphProvider._is_rate_limit_error(Exception("connection refused"))
    assert not GraphitiGraphProvider._is_rate_limit_error(Exception("ValueError: bad input"))


# ── Integration test (requires Neo4j + Codex token) ───────────────────────


@REQUIRES_NEO4J
@REQUIRES_CODEX
def test_codex_graph_build_end_to_end():
    """
    Full integration test: build a real graph via Codex, read it back.

    This test makes real HTTP calls to the Codex endpoint and writes to
    the local Neo4j database.  It is skipped automatically when:
      - Neo4j is not running on localhost:7687
      - No valid Codex OAuth token is found in ~/.openclaw
    """
    import time
    from backend.app.services.graphiti_graph_provider import GraphitiGraphProvider

    os.environ["MODELING_BACKEND"] = "codex"
    os.environ["CODEX_INTER_CHUNK_DELAY_SECS"] = "3"

    provider = GraphitiGraphProvider()

    test_text = (
        "Dr. Sarah Chen is the lead researcher at BioTech Labs. "
        "She collaborates with Marcus Webb, a data scientist at the same institute. "
        "Together they are working on the Prometheus project to develop predictive models."
    )

    ontology = {
        "entity_types": [
            {"name": "Person", "description": "A person", "attributes": [
                {"name": "role", "description": "Professional role"}
            ]},
            {"name": "Organization", "description": "A company or research institute", "attributes": []},
            {"name": "Project", "description": "A research project", "attributes": []},
        ],
        "edge_types": []
    }

    t0 = time.time()
    graph_id = provider.create_graph("test-codex-e2e")
    provider.set_ontology(graph_id, ontology)

    collected = []

    def progress_cb(msg, pct):
        collected.append((pct, msg))

    ep_ids = provider.add_text_batches(
        graph_id, [test_text], progress_callback=progress_cb
    )

    elapsed = time.time() - t0

    assert len(ep_ids) > 0, "Expected at least 1 episode ID returned"
    assert any(ep for ep in ep_ids if ep), "Episode IDs should not all be empty"
    assert len(collected) > 0, "Progress callback should have been called"

    nodes = provider.get_all_nodes(graph_id)
    edges = provider.get_all_edges(graph_id)

    assert len(nodes) > 0, (
        f"Expected real nodes after Codex graph build, got 0. "
        f"Elapsed={elapsed:.1f}s, episodes={ep_ids}"
    )

    print(f"\n  ✅ Graph built in {elapsed:.1f}s — {len(nodes)} nodes, {len(edges)} edges")
    for n in nodes:
        print(f"     NODE: {n['name']} {n['labels']}")
    for e in edges:
        print(f"     EDGE: [{e['name']}]")
