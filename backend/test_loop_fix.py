"""Quick smoke test for the dedicated event loop fix."""
import asyncio
import threading
import sys
import os

sys.path.insert(0, os.path.dirname(__file__))

from app.services.graphiti_graph_provider import _run_async, _DedicatedLoop

print("1. Import OK")

# Test basic coroutine execution
async def simple():
    return 42

r = _run_async(simple())
assert r == 42, f"Expected 42, got {r}"
print(f"2. Single coroutine: {r} ✓")

# Test multiple sequential coroutines (the bug: "Future attached to a different loop")
results = []
for i in range(5):
    async def numbered(n=i):
        await asyncio.sleep(0.01)
        return n
    results.append(_run_async(numbered()))

assert results == [0, 1, 2, 3, 4], f"Expected [0..4], got {results}"
print(f"3. Sequential coroutines from same thread: {results} ✓")

# Test from a worker thread (simulates Flask build_task thread)
thread_results = []
errors = []

def worker():
    try:
        for i in range(5):
            async def w(n=i):
                await asyncio.sleep(0.01)
                return n * 10
            thread_results.append(_run_async(w()))
    except Exception as e:
        errors.append(e)

t = threading.Thread(target=worker)
t.start()
t.join()

if errors:
    print(f"FAIL: Worker thread error: {errors[0]}")
    sys.exit(1)
    
assert thread_results == [0, 10, 20, 30, 40], f"Expected [0..40], got {thread_results}"
print(f"4. Sequential coroutines from worker thread: {thread_results} ✓")

# Test that semaphore works on the dedicated loop
async def sem_test():
    sem = asyncio.Semaphore(1)
    async with sem:
        return "acquired"

r = _run_async(sem_test())
assert r == "acquired"
print(f"5. Semaphore on dedicated loop: {r} ✓")

# Test semaphore reuse across calls (the actual bug scenario)
_shared_sem = None

async def make_sem():
    global _shared_sem
    _shared_sem = asyncio.Semaphore(1)
    return "created"

_run_async(make_sem())

for i in range(3):
    async def use_sem(n=i):
        async with _shared_sem:
            return f"sem-{n}"
    r = _run_async(use_sem())
    print(f"6.{i} Shared semaphore reuse: {r} ✓")

print("\n✅ All dedicated event loop tests passed!")
