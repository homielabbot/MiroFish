<div align="center">

<img src="./static/image/MiroFish_logo_compressed.jpeg" alt="MiroFish Logo" width="60%"/>

# MiroFish — Local-First Fork

**Run the full MiroFish swarm intelligence engine locally with Neo4j + Graphiti.  
No Zep Cloud dependency. Supports Codex (OAuth) mode for zero-API-key operation.**

[![License: AGPL-3.0](https://img.shields.io/badge/License-AGPL--3.0-blue.svg)](LICENSE)
[![Upstream](https://img.shields.io/badge/upstream-666ghj%2FMiroFish-orange)](https://github.com/666ghj/MiroFish)

</div>

---

## What's Different in This Fork

| Feature | Upstream MiroFish | This Fork |
|---|---|---|
| **Graph backend** | Zep Cloud (requires API key + account) | **Local Neo4j + Graphiti** — fully self-hosted |
| **LLM auth** | API key only | API key **or** Codex OAuth (no API key needed) |
| **Cloud dependencies** | Zep Cloud mandatory | **None** — runs 100% locally |
| **Modeling backend** | Single mode | Dual-mode selector (`api_key` / `codex`) |

Everything else — the ontology generator, agent profile builder, simulation config, OASIS simulation runner, and report agent — works the same as upstream.

### End-to-End Pipeline (Both Modes)

```
Upload docs → Ontology extraction → Graph build (Neo4j/Graphiti)
    → Agent profiles → Simulation config → OASIS simulation → Report
```

---

## Quick Start

### Prerequisites

- **Python 3.12+** (with `uv` or `pip`)
- **Node.js 18+** (for the frontend)
- **Neo4j 5** (via Docker — easiest)
- **An OpenAI API key** *or* **an OpenAI account** (for Codex mode)

### 1. Clone & Install

```bash
git clone https://github.com/homielabbot/MiroFish.git
cd MiroFish

# Backend
cd backend
uv sync            # or: pip install -r requirements.txt
cd ..

# Frontend
cd frontend
npm install
cd ..
```

### 2. Start Neo4j

```bash
docker run -d --name neo4j \
  -p 7474:7474 -p 7687:7687 \
  -e NEO4J_AUTH=neo4j/mirofish123 \
  neo4j:5
```

Verify at http://localhost:7474 (login: `neo4j` / `mirofish123`).

### 3. Configure Environment

```bash
cp .env.example .env
```

Edit `.env` — at minimum set your `LLM_API_KEY` (or switch to Codex mode).

**Key settings:**

| Variable | Default | Description |
|---|---|---|
| `GRAPH_PROVIDER` | `local` | `local` (Neo4j+Graphiti) or `zep` (Zep Cloud) |
| `MODELING_BACKEND` | `api_key` | `api_key` or `codex` |
| `LLM_API_KEY` | — | Your OpenAI (or compatible) API key |
| `LLM_MODEL_NAME` | `gpt-4o-mini` | Model for API key mode |
| `NEO4J_URI` | `bolt://localhost:7687` | Neo4j connection |

### 4. Start the Backend

```bash
cd backend
python run.py
```

Backend runs on `http://localhost:5001`.

### 5. Start the Frontend

```bash
cd frontend
npm run dev
```

Frontend runs on `http://localhost:3000` (or the port Vite assigns).

---

## Usage Modes

### Mode A: API Key (Recommended for Production)

1. Set `MODELING_BACKEND=api_key` in `.env`
2. Set `LLM_API_KEY` to your OpenAI (or compatible) API key
3. Set `GRAPH_PROVIDER=local`
4. Start backend & frontend — everything works out of the box

### Mode B: Codex (No API Key Required)

Codex mode routes all LLM calls through an OpenAI OAuth token, meaning you can use your ChatGPT subscription without a separate API key.

1. Set `MODELING_BACKEND=codex` in `.env`
2. Set `GRAPH_PROVIDER=local`
3. Log in with your OpenAI account through OpenClaw (one-time setup)
4. The backend auto-syncs the OAuth token from OpenClaw's credential store
5. Start backend & frontend

**Codex endpoints:**
- `POST /api/auth/codex/sync` — manually trigger token sync
- `GET /api/auth/codex/status` — check token status

See [`docs/modeling-backend.md`](docs/modeling-backend.md) for the full Codex flow.

---

## Architecture Overview

```
┌─────────────┐     ┌──────────────────────────────────────────────┐
│   Frontend   │────▶│                  Backend (Flask)              │
│  (Vue 3)     │     │                                              │
└─────────────┘     │  ┌──────────────────────────────────────┐    │
                     │  │  ModelingBackendSelector              │    │
                     │  │  (api_key ↔ codex)                   │    │
                     │  └──────────┬───────────────────────────┘    │
                     │             │                                 │
                     │  ┌──────────▼───────────────────────────┐    │
                     │  │  GraphFactory                         │    │
                     │  │  GRAPH_PROVIDER=local → Graphiti+Neo4j│    │
                     │  │  GRAPH_PROVIDER=zep   → Zep Cloud     │    │
                     │  └──────────────────────────────────────┘    │
                     │                                              │
                     │  Pipeline: Ontology → Graph Build →          │
                     │  Profiles → Sim Config → Simulation → Report │
                     └──────────────────────────────────────────────┘
                                        │
                              ┌─────────▼─────────┐
                              │   Neo4j 5 (local)  │
                              │   bolt://7687      │
                              └────────────────────┘
```

### Key Components Added in This Fork

| Component | File | Purpose |
|---|---|---|
| `GraphitiGraphProvider` | `backend/app/services/graphiti_graph_provider.py` | Local graph backend using Graphiti + Neo4j |
| `GraphFactory` | `backend/app/services/graph_factory.py` | Factory to select between local/Zep providers |
| `ModelingBackendSelector` | `backend/app/services/modeling_backend.py` | Dual-mode LLM auth routing |
| `GraphitiCodexLLMClient` | `backend/app/services/graphiti_codex_llm_client.py` | Custom LLM client for Codex+Graphiti |
| `OpenClawBridge` | `backend/app/services/openclaw_bridge.py` | Auto-sync OAuth tokens from OpenClaw |
| `CodexClient` | `backend/app/utils/codex_client.py` | OAuth token management |
| `LLMCredentialStore` | `backend/app/services/llm_credential_store.py` | Secure credential storage |

---

## License

This project is licensed under the [GNU Affero General Public License v3.0](LICENSE) — the same license as the upstream project.

## Credits

**MiroFish** was created by the team at [666ghj/MiroFish](https://github.com/666ghj/MiroFish) — a next-generation AI prediction engine powered by multi-agent swarm intelligence. This fork adds local-first graph storage and Codex authentication mode while preserving full compatibility with the upstream feature set.

Original authors and contributors: see the [upstream repository](https://github.com/666ghj/MiroFish).
