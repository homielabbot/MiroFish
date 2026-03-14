# MiroFish — OpenAI Dual-Auth Design

## Overview

MiroFish supports **two independent OpenAI authentication modes** that can
coexist in the same deployment:

| | Mode A — API Key | Mode B — OAuth Token |
|---|---|---|
| **Config source** | `.env` / env vars | `CredentialStore` (file-backed, per-user) |
| **Best for** | Background jobs, batch report generation | Interactive user-scoped calls |
| **Quota** | Shared API-key quota / billing | Per-user OpenAI account quota |
| **Credential type** | Static API key (`LLM_API_KEY`) | OAuth access token (+ optional refresh token) |
| **Works today?** | ✅ Yes | ⚠️ Partial — see provider limitation below |

---

## ⚠️ Provider Limitation (as of 2025-03)

> **OpenAI does not provide a public OAuth 2.0 Authorization Code flow for
> API access.**

Specifically:

- OpenAI's API uses **API keys only** for `api.openai.com/v1` calls.
- The "Sign in with ChatGPT" OAuth flow (ChatGPT Apps SDK / MCP connectors)
  exists for **ChatGPT plugin/action integration** — it does NOT grant tokens
  that work against the completion API.
- There is no publicly documented `https://auth.openai.com/oauth/authorize`
  endpoint for general third-party developer apps.
- OpenAI has not (as of 2025-03) published an OAuth App registration process
  for third-party applications.

**What this means for MiroFish:**

- `/api/auth/openai/login` and `/api/auth/openai/callback` are **fully
  implemented** with correct PKCE mechanics but will return HTTP 501 until
  `OPENAI_CLIENT_ID` and `OPENAI_CLIENT_SECRET` are set.
- All token CRUD endpoints (credential store, resolve, etc.) work today.
- The 501 response body includes `provider_limitation` with a machine-readable
  explanation and a list of what's missing.

---

## Mode A — API Key (default, recommended)

Set in `.env`:

```env
LLM_API_KEY=sk-...
LLM_BASE_URL=https://api.openai.com/v1   # or any OpenAI-compatible endpoint
LLM_MODEL_NAME=gpt-4o-mini
```

Works with any OpenAI-compatible provider (Alibaba Cloud Bailian, Azure OpenAI,
local Ollama, etc.).

All background/unattended jobs (report generation, simulation runs, graph
ingestion) **must** use this mode because they run server-side without a user
session.

---

## Mode B — OAuth Token (user-scoped)

OAuth credentials are stored per-user in
`backend/uploads/credentials/oauth_tokens.json` via the `CredentialStore`
service.  Tokens are currently **not encrypted at rest** — suitable for local
or trusted-server deployments only.

### What is implemented

| Component | Status | Notes |
|---|---|---|
| `CredentialStore` CRUD | ✅ Working | upsert / get / delete / list |
| `CredentialStore.resolve()` | ✅ Working | picks api_key or oauth mode |
| `OAuthStateStore` (PKCE) | ✅ Implemented | in-memory, TTL-bounded state |
| `PKCEHelper` (RFC 7636 S256) | ✅ Implemented | code_verifier + code_challenge |
| `GET /api/auth/openai/login` | ⚠️ Ready / Blocked | returns 501 — needs provider |
| `GET /api/auth/openai/callback` | ⚠️ Ready / Blocked | returns 501 — needs provider |
| `POST /api/auth/openai/token/refresh` | ⚠️ Ready / Blocked | returns 501 — needs provider |
| Manual credential POST | ✅ Working | bypass OAuth; paste token directly |

### REST API

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/auth/openai/status` | Show which auth modes are active |
| `GET` | `/api/auth/openai/login` | Start OAuth PKCE flow (501 until provider configured) |
| `GET` | `/api/auth/openai/callback` | OAuth code exchange (501 until provider configured) |
| `POST` | `/api/auth/openai/token/refresh` | Refresh an expired OAuth token (501 until provider configured) |
| `POST` | `/api/auth/openai/credential` | Store/update an OAuth credential manually |
| `GET` | `/api/auth/openai/credential/<id>` | Get credential metadata (token redacted) |
| `DELETE` | `/api/auth/openai/credential/<id>` | Remove a credential |
| `GET` | `/api/auth/openai/credentials` | List all credentials |
| `POST` | `/api/auth/openai/resolve` | Debug: show which credential would be used |

#### Example: check status (always works)

```bash
curl http://localhost:5000/api/auth/openai/status
```

#### Example: manually store an OAuth access token (always works)

```bash
curl -X POST http://localhost:5000/api/auth/openai/credential \
  -H "Content-Type: application/json" \
  -d '{
    "credential_id": "user_alice",
    "access_token": "sk-...",
    "expires_in": 3600,
    "label": "Alice OpenAI"
  }'
```

#### Example: start OAuth login (returns 501 until provider configured)

```bash
curl -i "http://localhost:5000/api/auth/openai/login?user_id=alice"
# → HTTP 501 with { "provider_limitation": { "status": "NOT_AVAILABLE", ... } }
```

---

## Using OAuth credentials in code

```python
from app.services.llm_credential_store import CredentialStore
from app.utils.llm_client import LLMClient

# Resolve: prefer the user's OAuth token, fall back to env-var API key
resolved = CredentialStore.resolve(
    credential_id="user_alice",   # None = skip OAuth lookup
    prefer_oauth=False,           # True = pick any valid OAuth cred
)

# Build a client with the resolved credential
client = LLMClient.from_resolved(resolved)

# Use normally
response = client.chat([{"role": "user", "content": "Hello"}])
```

---

## What's needed to enable the full OAuth login flow

### Step 1: OpenAI OAuth App registration

OpenAI's API-level OAuth is **not publicly available** as of 2025-03.  When it
becomes available, the steps will be:

1. Register an OAuth App in the OpenAI developer console.
2. Obtain a `client_id` and `client_secret`.
3. Register your callback URL (default: `http://localhost:5000/api/auth/openai/callback`).

### Step 2: Configure environment variables

```env
OPENAI_CLIENT_ID=your-client-id
OPENAI_CLIENT_SECRET=your-client-secret
OPENAI_REDIRECT_URI=http://your-server/api/auth/openai/callback
```

Once these are set, `/api/auth/openai/login` and `/api/auth/openai/callback`
will work immediately — **no code changes needed**.

### Step 3: Confirm endpoint URLs

The placeholder endpoints used in the implementation are:

```
Authorization: https://auth.openai.com/oauth/authorize
Token:         https://auth.openai.com/oauth/token
Scope:         openai.api
```

These should be updated in `backend/app/api/auth.py` (`OPENAI_AUTH_URL`,
`OPENAI_TOKEN_URL`, `OPENAI_DEFAULT_SCOPE`) once OpenAI publishes official docs.

---

## PKCE Flow Diagram (when provider is configured)

```
User                  MiroFish Backend                 OpenAI
 │                          │                              │
 │  GET /auth/openai/login  │                              │
 │─────────────────────────▶│                              │
 │                          │ 1. generate state (CSRF)     │
 │                          │ 2. generate code_verifier    │
 │                          │ 3. compute code_challenge    │
 │                          │    = BASE64URL(SHA256(cv))   │
 │                          │ 4. store {state, cv} in mem  │
 │  HTTP 302 redirect       │                              │
 │◀─────────────────────────│                              │
 │                          │                              │
 │  GET /oauth/authorize    │                              │
 │  ?client_id=...          │                              │
 │  &code_challenge=...     │                              │
 │  &state=...              │                              │
 │─────────────────────────────────────────────────────────▶
 │                                                         │
 │   User logs in / consents                               │
 │◀─────────────────────────────────────────────────────────
 │  GET /api/auth/openai/callback                          │
 │  ?code=AUTH_CODE&state=STATE                            │
 │─────────────────────────▶│                              │
 │                          │ 5. validate state (CSRF OK)  │
 │                          │ 6. pop {cv} from state store │
 │                          │ 7. POST /oauth/token         │
 │                          │    code + cv + client_creds  │
 │                          │─────────────────────────────▶│
 │                          │     access_token + refresh   │
 │                          │◀─────────────────────────────│
 │                          │ 8. CredentialStore.upsert()  │
 │  200 OK / redirect       │                              │
 │◀─────────────────────────│                              │
```

---

## Security notes

- **Tokens are stored in plaintext JSON** on disk.  Production deployments
  must encrypt at rest (AES-256 or similar).
- **PKCE state tokens are in-memory only** (TTL: 10 minutes).  Server restarts
  will clear pending flows.
- **State validation is single-use** — replay attacks return HTTP 400.
- **Open-redirect protection**: `redirect_after` must be on the same origin as
  the server.
- `prefer_oauth` in `CredentialStore.resolve()` is currently global (not
  scoped to a user session); tighten this for multi-user deployments.

---

## Architecture diagram

```
┌────────────────────────────────────────────────────────────────┐
│                        MiroFish Backend                        │
│                                                                │
│  ┌──────────────┐   resolve()   ┌────────────────────────┐    │
│  │  LLM caller  │ ─────────────▶│   CredentialStore      │    │
│  │  (services/  │               │   (llm_credential_     │    │
│  │   report,    │               │    store.py)            │    │
│  │   sim, etc.) │◀─────────────│                        │    │
│  └──────┬───────┘  ResolvedCred │  • mode: api_key       │    │
│         │                       │  • mode: oauth          │    │
│         │ LLMClient             │  • falls back to env    │    │
│         │ .from_resolved()      └──────────┬─────────────┘    │
│         ▼                                  │                   │
│  ┌──────────────┐                          │ disk I/O          │
│  │  OpenAI SDK  │                          ▼                   │
│  │  (api_key or │               uploads/credentials/          │
│  │   oauth tok) │               oauth_tokens.json             │
│  └──────────────┘                                              │
│                                                                │
│  ┌──────────────────────────────────────────────────────────┐  │
│  │  /api/auth/openai/*   (auth.py blueprint)                │  │
│  │                                                          │  │
│  │  ✅ status | credential CRUD | resolve (debug)           │  │
│  │  ⚠️  login (PKCE) | callback (token exchange)           │  │
│  │       → returns 501 until provider configured            │  │
│  │                                                          │  │
│  │  OAuthStateStore  ← PKCE state (in-memory, TTL 10m)     │  │
│  │  PKCEHelper       ← S256 code_verifier / code_challenge  │  │
│  └──────────────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────────────┘

Mode A:  .env ──▶ Config.LLM_API_KEY ──▶ CredentialStore.resolve()
Mode B:  /login ──▶ OAuthStateStore.create() ──▶ redirect to OpenAI
         OpenAI ──▶ /callback ──▶ token exchange ──▶ CredentialStore.upsert()
         OR: manual POST /api/auth/openai/credential ──▶ CredentialStore.upsert()
```
