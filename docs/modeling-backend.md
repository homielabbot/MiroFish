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

**⚠ Partial Implementation Status:**

| Feature | Status |
|---------|--------|
| Token storage in CredentialStore | ✅ Implemented |
| `get_llm_client()` resolves OAuth token | ✅ Implemented |
| `oasis_profile_generator.py` uses selector | ✅ Patched |
| `simulation_config_generator.py` uses selector | ✅ Patched |
| Full OAuth PKCE login/redirect flow | 🚧 Scaffolded (blocked on OpenAI publishing public OAuth App registration) |
| OpenClaw "openai-codex" provider broker | 🚧 TODO |
| Token auto-refresh | 🚧 TODO |
| `/api/auth/codex/status` endpoint | 🚧 TODO |
| Call sites in `report_agent.py`, `zep_tools.py`, `ontology_generator.py` | ✅ Already use `LLMClient` (will respect selector once TODO below is done) |

**Important limitation:**  
An OpenAI OAuth access token that grants quota on `api.openai.com/v1` is
*different* from a ChatGPT web subscription.  Web logins do **not** give API
access.  This mode requires either:
- A token from OpenAI's OAuth App flow (not yet publicly available), or
- A manually-obtained API key pasted as an "OAuth token" via the credential
  endpoint (functionally identical to `api_key` mode in that case).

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
| `services/oasis_profile_generator.py` | ✅ Patched — uses `get_llm_client()` via `ModelingBackendSelector` |
| `services/simulation_config_generator.py` | ✅ Patched — uses `get_llm_client()` via `ModelingBackendSelector` |
| `services/report_agent.py` | ✅ Already uses `LLMClient` — transparent once `LLMClient` injects from selector (TODO) |
| `services/zep_tools.py` | ✅ Already uses `LLMClient` — same TODO |
| `services/local_tools_service.py` | ✅ Already uses `LLMClient` — same TODO |
| `services/ontology_generator.py` | ✅ Already uses `LLMClient` — same TODO |

**TODO (follow-up PR):** Make `LLMClient()` default constructor call
`get_llm_client()` or at least honor `MODELING_BACKEND` directly, so all
existing `LLMClient()` call sites in `report_agent.py` etc. automatically
pick up the backend selector without requiring changes at each call site.

---

## Testing

```bash
# Test api_key mode (default):
MODELING_BACKEND=api_key LLM_API_KEY=sk-... python -c "
from backend.app.services.modeling_backend import get_llm_client
llm = get_llm_client()
print(llm.auth_mode, llm.model)
"

# Test codex mode (requires stored token):
# 1. Store a token:
curl -X POST http://localhost:5000/api/auth/openai/credential \
  -H 'Content-Type: application/json' \
  -d '{"credential_id":"test","access_token":"sk-..."}'

# 2. Switch backend:
MODELING_BACKEND=codex python -c "
from backend.app.services.modeling_backend import get_llm_client
llm = get_llm_client(credential_id='test')
print(llm.auth_mode, llm.model)
"
```
