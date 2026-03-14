# MiroFish Modeling Backend Selector

MiroFish can route all LLM modeling calls through one of two **backends**.
The choice is controlled by the `MODELING_BACKEND` environment variable.

---

## Backends

### `api_key` (default — stable)

Uses a directly-configured API key.  
Works with OpenAI, Alibaba DashScope, Azure OpenAI, and any
OpenAI-SDK-compatible provider.

**Required env vars:**
```
MODELING_BACKEND=api_key    # or omit — api_key is the default
LLM_API_KEY=sk-...
LLM_BASE_URL=https://api.openai.com/v1       # or any compatible endpoint
LLM_MODEL_NAME=gpt-4o-mini
```

This is the **recommended mode** for background jobs, report generation,
simulation runs, and graph construction.

---

### `codex` (partial — OAuth login)

Routes calls through an OAuth access token obtained by the user logging in
with their OpenAI/Codex account.

**When to use:**
- The user wants to consume their personal OpenAI quota rather than a shared
  API key.
- The user has explicitly chosen "Log in with Codex" in the MiroFish UI.

**How it works (current implementation):**

1. An OAuth access token is stored in MiroFish's CredentialStore via:
   ```
   POST /api/auth/openai/credential
   {
     "credential_id": "<user-id-or-label>",
     "access_token": "<token>",
     "expires_at": 1234567890
   }
   ```
2. Set `MODELING_BACKEND=codex` in `.env`.
3. All `get_llm_client()` calls resolve the stored OAuth token and pass it
   as the Bearer token to `api.openai.com/v1`.

**Implementation Status:**

| Feature | Status |
|---------|--------|
| Token storage in CredentialStore | ✅ Implemented |
| `get_llm_client()` resolves OAuth token | ✅ Implemented |
| `oasis_profile_generator.py` uses selector | ✅ Patched |
| `simulation_config_generator.py` uses selector | ✅ Patched |
| `report_agent.py` uses selector | ✅ Patched |
| `zep_tools.py` lazy `llm` property uses selector | ✅ Patched |
| `ontology_generator.py` uses selector | ✅ Patched |
| OpenClaw Bridge (auto-import from `~/.openclaw`) | ✅ Implemented (`openclaw_bridge.py`) |
| Auto-sync on first `resolve()` call (no manual setup) | ✅ Implemented |
| `/api/auth/codex/status` endpoint | ✅ Implemented |
| `/api/auth/codex/sync` endpoint | ✅ Implemented |
| Token auto-refresh via `refresh_token` | ✅ Implemented (in bridge) |
| End-to-end test suite (`tests/test_codex_mode_e2e.py`) | ✅ 17/17 passing |
| Full OAuth PKCE login/redirect flow | 🚧 Scaffolded (blocked on OpenAI publishing public OAuth App registration) |

**How Codex mode actually works (current implementation):**

MiroFish uses the **OpenClaw openai-codex OAuth token** that is already stored
locally on the machine when the user has logged in via the OpenClaw UI.

The OpenClaw OAuth token (`openai-codex:default` profile) is a JWT with:
- `aud: https://api.openai.com/v1` — valid for direct API calls
- `iss: https://auth.openai.com` — issued by OpenAI's auth service
- Expiry ~7 days, renewable via refresh_token

This is a **real OpenAI OAuth token** that authenticates correctly to
`api.openai.com/v1/chat/completions`.

**Important — API credits:**  
Authentication succeeds; execution requires the OpenAI account to have
API billing credits.  Add credits at platform.openai.com/account/billing.

**Quickstart for Codex mode:**
```bash
# 1. Log in with OpenAI/Codex via OpenClaw UI (once).

# 2. Sync the token into MiroFish:
curl -X POST http://localhost:5000/api/auth/codex/sync

# 3. Activate Codex mode:
echo "MODELING_BACKEND=codex" >> .env

# 4. Restart the server.  All LLM calls now use your OpenAI OAuth token.
```

Or simply set `MODELING_BACKEND=codex` — the bridge auto-syncs on first call.

---

## Implementation Architecture

```
MODELING_BACKEND env var
        │
        ▼
 ModelingBackendSelector.get()
        │
        ▼
  ModelingBackend(mode="api_key"|"codex")
        │
        ▼
  backend.build_client(credential_id=...)
        │
        ├── api_key mode → LLMClient()  (reads LLM_API_KEY from env)
        │
        └── codex mode  → CredentialStore.resolve(prefer_oauth=True)
                               │
                               ├── found OAuth token → LLMClient.from_resolved()
                               └── no token found    → fallback to api_key
```

**Entry point for all services:**
```python
from app.services.modeling_backend import get_llm_client

llm = get_llm_client()                    # any mode, no user context
llm = get_llm_client(credential_id="u1") # codex mode with specific user token
result = llm.chat([{"role": "user", "content": "Hello"}])
```

---

## Call Site Audit

| File | Status |
|------|--------|
| `services/oasis_profile_generator.py` | ✅ Patched — uses `get_llm_client()` |
| `services/simulation_config_generator.py` | ✅ Patched — uses `get_llm_client()` |
| `services/report_agent.py` | ✅ Patched — `ReportAgent.__init__` uses `get_llm_client()` |
| `services/zep_tools.py` | ✅ Patched — lazy `llm` property uses `get_llm_client()` |
| `services/local_tools_service.py` | ✅ Covered — inherits from `ZepToolsService`; `llm` property now honours selector |
| `services/ontology_generator.py` | ✅ Patched — `OntologyGenerator.__init__` uses `get_llm_client()` |

All major LLM call sites now route through `get_llm_client()` and honour the
`MODELING_BACKEND` selector. The only remaining `LLMClient()` bare
construction is inside `ModelingBackend.build_client()` itself (intentional —
that is the `api_key` mode implementation path).

---

## Testing

```bash
# Run the full Codex mode end-to-end test suite (17 checks):
cd /path/to/MiroFish
backend/.venv/bin/python backend/tests/test_codex_mode_e2e.py

# Test api_key mode (default):
MODELING_BACKEND=api_key backend/.venv/bin/python -c "
from backend.app.services.modeling_backend import get_llm_client
llm = get_llm_client()
print(llm.auth_mode, llm.model)
"

# Test codex mode — auto-sources token from OpenClaw:
MODELING_BACKEND=codex backend/.venv/bin/python -c "
from backend.app.services.modeling_backend import get_llm_client
llm = get_llm_client()
print(llm.auth_mode, llm.model)   # → oauth  gpt-4o-mini
"

# Check bridge status:
curl http://localhost:5000/api/auth/codex/status

# Manually sync OpenClaw token:
curl -X POST http://localhost:5000/api/auth/codex/sync
```
