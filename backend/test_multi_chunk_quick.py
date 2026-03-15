"""
Quick multi-chunk test — validates no loop/coroutine errors on chunk 2+.
More verbose logging to track progress.
"""
import os
import sys
import time
import threading
import logging

sys.path.insert(0, os.path.dirname(__file__))

# Enable debug logging
logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(levelname)s: %(message)s')

os.environ["MODELING_BACKEND"] = "codex"
os.environ["GRAPH_PROVIDER"] = "local"
os.environ["NEO4J_URI"] = "bolt://localhost:7687"
os.environ["NEO4J_USER"] = "neo4j"
os.environ["NEO4J_PASSWORD"] = "mirofish123"
os.environ["CODEX_MODEL_NAME"] = "gpt-5.4"
os.environ["CODEX_GRAPHITI_CONCURRENCY"] = "1"
os.environ["CODEX_GRAPHITI_MIN_DELAY_SECS"] = "1"
os.environ["CODEX_INTER_CHUNK_DELAY_SECS"] = "2"
os.environ["SEMAPHORE_LIMIT"] = "1"
# Faster retries for test
os.environ["CODEX_GRAPHITI_MAX_RETRIES"] = "5"
os.environ["CODEX_GRAPHITI_INITIAL_BACKOFF"] = "5"

from app.services.graphiti_graph_provider import GraphitiGraphProvider

# 3 short chunks
CHUNKS = [
    "Alice Johnson is a software engineer at TechCorp in Seattle.",
    "Bob Smith is Alice Johnson's manager at TechCorp. He leads the platform team.",
    "TechCorp launched Project Atlas, led by Bob Smith and Alice Johnson together.",
]

ONTOLOGY = {
    "entity_types": [
        {"name": "Person", "description": "A person", "attributes": [
            {"name": "role", "description": "Job role"},
        ]},
        {"name": "Organization", "description": "A company", "attributes": []},
        {"name": "Project", "description": "A project", "attributes": []},
    ],
    "edge_types": []
}


def run():
    provider = GraphitiGraphProvider()
    graph_id = provider.create_graph("test-quick-multi")
    provider.set_ontology(graph_id, ONTOLOGY)

    def progress(msg, pct):
        print(f"  [{pct*100:5.1f}%] {msg}", flush=True)

    t0 = time.time()
    print(f"\nStarting multi-chunk ingestion ({len(CHUNKS)} chunks)...\n", flush=True)

    try:
        ep_ids = provider.add_text_batches(
            graph_id, CHUNKS, batch_size=1, progress_callback=progress,
        )
    except Exception as e:
        elapsed = time.time() - t0
        print(f"\n❌ FAILED after {elapsed:.1f}s: {e}", flush=True)

        # Check if it's the old loop/coroutine bug
        err_str = str(e).lower()
        if "future attached to a different loop" in err_str:
            print("   ⚠️  This is the OLD bug — _DedicatedLoop fix not working!", flush=True)
        elif "cannot reuse already awaited coroutine" in err_str:
            print("   ⚠️  This is the OLD coroutine reuse bug!", flush=True)
        elif "rate limit" in err_str or "429" in err_str:
            print("   ℹ️  Rate limit error — the loop fix works but Codex is throttling", flush=True)
        else:
            print(f"   ℹ️  Different error type: {type(e).__name__}", flush=True)

        import traceback
        traceback.print_exc()
        return

    elapsed = time.time() - t0
    print(f"\n✅ Ingestion completed in {elapsed:.1f}s — {len(ep_ids)} episodes", flush=True)

    nodes = provider.get_all_nodes(graph_id)
    edges = provider.get_all_edges(graph_id)
    print(f"   Nodes: {len(nodes)}", flush=True)
    for n in nodes:
        print(f"     {n['name']} {n['labels']}", flush=True)
    print(f"   Edges: {len(edges)}", flush=True)
    for e in edges:
        print(f"     [{e['name']}] {e.get('fact', '')[:80]}", flush=True)


# Run from worker thread (simulates Flask)
error_holder = []

def worker():
    try:
        run()
    except Exception as e:
        error_holder.append(e)
        import traceback
        traceback.print_exc()

t = threading.Thread(target=worker)
t.start()
t.join(timeout=900)

if error_holder:
    print(f"\n❌ Worker thread failed: {error_holder[0]}")
    sys.exit(1)
elif t.is_alive():
    print("\n❌ Worker thread timed out (15 min)")
    sys.exit(1)
