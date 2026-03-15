"""
Multi-chunk graph build smoke test — validates the dedicated event loop fix.

This test exercises the exact code path that previously failed with:
  - "Future attached to a different loop"
  - "cannot reuse already awaited coroutine"

The fix: _DedicatedLoop ensures ALL async Graphiti calls go through a single
long-lived event loop thread, so asyncio.Semaphore and Future objects stay
on one consistent loop across sequential chunk ingestions.

Requires:
  - Neo4j running on localhost:7687
  - Valid Codex OAuth token in OpenClaw store

Run:
    cd backend
    source .venv/bin/activate
    python test_multi_chunk_fix.py
"""
import os
import sys
import time
import threading

sys.path.insert(0, os.path.dirname(__file__))

os.environ.setdefault("MODELING_BACKEND", "codex")
os.environ.setdefault("GRAPH_PROVIDER", "local")
os.environ.setdefault("NEO4J_URI", "bolt://localhost:7687")
os.environ.setdefault("NEO4J_USER", "neo4j")
os.environ.setdefault("NEO4J_PASSWORD", "mirofish123")
os.environ.setdefault("CODEX_MODEL_NAME", "gpt-5.4")
os.environ.setdefault("CODEX_GRAPHITI_CONCURRENCY", "1")
os.environ.setdefault("CODEX_GRAPHITI_MIN_DELAY_SECS", "2")
os.environ.setdefault("CODEX_INTER_CHUNK_DELAY_SECS", "3")

# ── Preflight checks ─────────────────────────────────────────────────────

def check_neo4j():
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
    except Exception as e:
        print(f"❌ Neo4j not available: {e}")
        return False


def check_codex():
    try:
        from app.services.openclaw_bridge import OpenClawBridge
        status = OpenClawBridge().status()
        if status.get("token_present") and status.get("token_valid"):
            return True
        print(f"❌ Codex token not valid: {status}")
        return False
    except Exception as e:
        print(f"❌ Codex token check failed: {e}")
        return False


if not check_neo4j():
    sys.exit(1)
if not check_codex():
    sys.exit(1)

print("✓ Neo4j and Codex token both available\n")

# ── Multi-chunk test ──────────────────────────────────────────────────────

from app.services.graphiti_graph_provider import GraphitiGraphProvider

# 3 distinct chunks to force multiple sequential add_episode calls
CHUNKS = [
    "Dr. Sarah Chen is the lead researcher at BioTech Labs in San Francisco. "
    "She specializes in computational biology and machine learning applications "
    "for protein structure prediction.",

    "Marcus Webb is a senior data scientist who works alongside Dr. Chen at "
    "BioTech Labs. He leads the data infrastructure team and maintains the "
    "company's high-performance computing cluster.",

    "The Prometheus Project is BioTech Labs' flagship research initiative. "
    "Dr. Chen and Marcus Webb co-lead this project, which aims to develop "
    "AI-powered drug discovery pipelines using novel graph neural networks.",
]

ONTOLOGY = {
    "entity_types": [
        {"name": "Person", "description": "A person", "attributes": [
            {"name": "role", "description": "Professional role"},
            {"name": "specialty", "description": "Area of expertise"},
        ]},
        {"name": "Organization", "description": "A company or institute", "attributes": [
            {"name": "location", "description": "Where the organization is based"},
        ]},
        {"name": "Project", "description": "A research project or initiative", "attributes": [
            {"name": "goal", "description": "What the project aims to achieve"},
        ]},
    ],
    "edge_types": []
}


def run_test():
    """Run the multi-chunk graph build from a worker thread (simulates Flask)."""
    provider = GraphitiGraphProvider()
    
    graph_id = provider.create_graph("test-multi-chunk-fix")
    print(f"  Created graph: {graph_id}")
    
    provider.set_ontology(graph_id, ONTOLOGY)
    print(f"  Ontology set: {len(ONTOLOGY['entity_types'])} entity types")
    
    progress_log = []
    def progress_cb(msg, pct):
        progress_log.append((pct, msg))
        print(f"  [{pct*100:5.1f}%] {msg}")
    
    t0 = time.time()
    
    # THIS IS THE CRITICAL CALL — previously failed on chunk 2+ with:
    #   "Future attached to a different loop"
    #   "cannot reuse already awaited coroutine"
    ep_ids = provider.add_text_batches(
        graph_id,
        CHUNKS,
        batch_size=1,  # Force one chunk at a time to exercise sequential loop reuse
        progress_callback=progress_cb,
    )
    
    elapsed = time.time() - t0
    
    print(f"\n  Ingestion completed in {elapsed:.1f}s")
    print(f"  Episode IDs returned: {len(ep_ids)}")
    
    # Read back
    nodes = provider.get_all_nodes(graph_id)
    edges = provider.get_all_edges(graph_id)
    
    print(f"\n  === Results ===")
    print(f"  Nodes: {len(nodes)}")
    for n in nodes:
        print(f"    {n['name']} {n['labels']}")
    print(f"  Edges: {len(edges)}")
    for e in edges:
        print(f"    [{e['name']}] {e.get('fact', '')[:80]}")
    
    return {
        "graph_id": graph_id,
        "chunks": len(CHUNKS),
        "episode_ids": len(ep_ids),
        "nodes": len(nodes),
        "edges": len(edges),
        "elapsed": elapsed,
    }


# Run from a background thread just like the Flask build_task does
print("Starting multi-chunk graph build from worker thread...")
print(f"Chunks: {len(CHUNKS)}")
print()

result = {}
error = None

def worker():
    global result, error
    try:
        result = run_test()
    except Exception as e:
        import traceback
        error = e
        traceback.print_exc()

t = threading.Thread(target=worker)
t.start()
t.join(timeout=600)  # 10 min max

if error:
    print(f"\n❌ FAILED: {error}")
    sys.exit(1)

print(f"\n{'='*60}")
if result.get("episode_ids", 0) >= len(CHUNKS):
    if result.get("nodes", 0) > 0:
        print(f"✅ SUCCESS: Multi-chunk Codex graph build works!")
        print(f"   {result['chunks']} chunks → {result['episode_ids']} episodes "
              f"→ {result['nodes']} nodes, {result['edges']} edges "
              f"in {result['elapsed']:.1f}s")
    else:
        print(f"⚠️  PARTIAL: All {result['episode_ids']} episodes ingested but "
              f"0 nodes extracted — LLM extraction may need tuning")
else:
    failed = len(CHUNKS) - result.get("episode_ids", 0)
    print(f"⚠️  PARTIAL: {failed}/{len(CHUNKS)} chunks failed to ingest")
    if result.get("nodes", 0) > 0:
        print(f"   But {result['nodes']} nodes were still extracted from successful chunks")

print(f"   Graph ID: {result.get('graph_id', 'unknown')}")
