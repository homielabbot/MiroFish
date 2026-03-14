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
| **ChatGPT web login?** | ❌ Not related | ⚠️ Not the same thing (see note below) |

> ⚠️ **Important**: "Sign in with OpenAI" (ChatGPT web login) does **not**
> grant API call quota.  OpenAI's OAuth flow for API access is a separate
> product/process from ChatGPT account login.  The two modes described here
> remain separate credential namespaces with separate billing.

---

## Mode A — API Key (default)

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

### Current capabilities (implemented)

- `CredentialStore.upsert(OAuthCredential(…))` — persist a token
- `CredentialStore.get(credential_id)` — retrieve
- `CredentialStore.resolve(credential_id, prefer_oauth)` — pick the right credential
- `LLMClient.from_resolved(resolved)` — build a client from a resolved credential
- REST endpoints at `/api/auth/openai/*` (see below)

### REST API

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/auth/openai/status` | Show which auth modes are active |
| `POST` | `/api/auth/openai/credential` | Store/update an OAuth credential |
| `GET` | `/api/auth/openai/credential/<id>` | Get credential metadata (token redacted) |
| `DELETE` | `/api/auth/openai/credential/<id>` | Remove a credential |
| `GET` | `/api/auth/openai/credentials` | List all credentials |
| `POST` | `/api/auth/openai/resolve` | Debug: show which credential would be used |

#### Example: manually store an OAuth access token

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

#### Example: check status

```bash
curl http://localhost:5000/api/auth/openai/status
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

## What remains for a full OAuth UX flow

The following pieces are **not yet implemented**:

### 1. OpenAI OAuth App registration

OpenAI's API-level OAuth is currently restricted / in early access.  Steps when
available:

1. Register an OAuth App in the OpenAI developer console.
2. Get `client_id` and `client_secret`.
3. Set `OPENAI_CLIENT_ID`, `OPENAI_CLIENT_SECRET`, `OPENAI_REDIRECT_URI` in `.env`.

### 2. Login redirect endpoint

```
GET /api/auth/openai/login?user_id=<id>&redirect_after=<url>
```

Should:
- Generate a PKCE `code_verifier` + `code_challenge`
- Store `code_verifier` in a server-side session keyed by `state`
- Redirect to:
  ```
  https://openai.com/oauth/authorize
    ?client_id=OPENAI_CLIENT_ID
    &response_type=code
    &redirect_uri=OPENAI_REDIRECT_URI
    &scope=openai.model.request
    &state=<signed_state>
    &code_challenge=<challenge>
    &code_challenge_method=S256
  ```

### 3. OAuth callback endpoint

```
GET /api/auth/openai/callback?code=<code>&state=<state>
```

Should:
- Verify `state` (CSRF)
- Retrieve `code_verifier` from session
- Exchange `code` for tokens:
  ```
  POST https://openai.com/oauth/token
    grant_type=authorization_code
    code=<code>
    redirect_uri=OPENAI_REDIRECT_URI
    code_verifier=<code_verifier>
    client_id=OPENAI_CLIENT_ID
    client_secret=OPENAI_CLIENT_SECRET
  ```
- Parse `access_token`, `refresh_token`, `expires_in`
- Call `CredentialStore.upsert(OAuthCredential(…))`
- Redirect user back to frontend

### 4. Token refresh

When `CredentialStore.resolve()` returns a credential where `is_expired()` is
`True`, a refresh should be triggered:

```
POST https://openai.com/oauth/token
  grant_type=refresh_token
  refresh_token=<refresh_token>
  client_id=OPENAI_CLIENT_ID
  client_secret=OPENAI_CLIENT_SECRET
```

Auto-refresh hook should live in `CredentialStore.resolve()` or a dedicated
`CredentialRefresher` service.

### 5. Frontend UI

- "Connect OpenAI Account" button → calls `/api/auth/openai/login`
- Auth status indicator in settings page
- Fallback message when API key quota is exhausted and no OAuth token is available

### 6. Security hardening

- Encrypt tokens at rest in `oauth_tokens.json`
- Move to a proper database (SQLite/Postgres) for multi-user deployments
- Session-scoped state tokens with short TTL for CSRF protection
- Scope the `prefer_oauth` logic to actual user sessions (not global)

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
│  │  status | credential CRUD | resolve (debug)              │  │
│  │                                                          │  │
│  │  TODO: /login (redirect) | /callback (token exchange)   │  │
│  └──────────────────────────────────────────────────────────┘  │
└────────────────────────────────────────────────────────────────┘

Mode A:  .env ──▶ Config.LLM_API_KEY ──▶ CredentialStore.resolve()
Mode B:  User token ──▶ POST /api/auth/openai/credential
                    ──▶ CredentialStore.upsert()
                    ──▶ CredentialStore.resolve(credential_id=...)
```
