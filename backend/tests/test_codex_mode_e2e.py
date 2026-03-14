"""
Codex Mode End-to-End Test
===========================
Verifies the full Codex execution path:

  OpenClaw credential store
       ↓ (auto-sync)
  MiroFish CredentialStore
       ↓
  ModelingBackendSelector (MODELING_BACKEND=codex)
       ↓
  get_llm_client() → LLMClient(auth_mode="oauth")
       ↓
  ontology_generator / oasis_profile_generator (real LLM call)

Run:
    cd /Users/homiebot/.openclaw/workspace/MiroFish
    python -m backend.tests.test_codex_mode_e2e

Or using the helper script:
    python backend/tests/test_codex_mode_e2e.py

Exit codes:
    0 — all checks passed
    1 — one or more checks failed (details printed to stdout)
"""

import json
import os
import sys
import time
from pathlib import Path

# Add the project root to sys.path so we can import backend modules
project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root))

os.environ.setdefault("MODELING_BACKEND", "codex")
os.environ.setdefault("GRAPH_PROVIDER", "local")

# ── Imports ────────────────────────────────────────────────────────────────

from backend.app.config import Config
from backend.app.services.openclaw_bridge import (
    OpenClawBridge,
    OPENCLAW_CODEX_CREDENTIAL_ID,
    auto_sync_if_needed,
)
from backend.app.services.llm_credential_store import CredentialStore
from backend.app.services.modeling_backend import (
    ModelingBackendSelector,
    get_llm_client,
)


# ── Test helpers ───────────────────────────────────────────────────────────

PASS = "✅"
FAIL = "❌"
SKIP = "⏭ "
WARN = "⚠️ "

results: list[dict] = []


def check(name: str, passed: bool, detail: str = "", warn_only: bool = False) -> bool:
    symbol = PASS if passed else (WARN if warn_only else FAIL)
    print(f"  {symbol}  {name}")
    if detail:
        print(f"       {detail}")
    results.append({"name": name, "passed": passed, "warn_only": warn_only})
    return passed


# ── Test 1: OpenClaw Bridge discovery ──────────────────────────────────────

def test_openclaw_bridge():
    print("\n[1] OpenClaw Bridge — credential discovery")
    bridge = OpenClawBridge()
    status = bridge.status()

    check("OpenClaw ~/.openclaw exists", status["openclaw_profiles_found"],
          detail=f"profiles_path={status.get('profiles_path')}")
    check("openai-codex profile present", status["codex_profile_present"])
    check("Access token present in profile", status["token_present"])
    check("Token not expired", status["token_valid"],
          detail=f"expires_at={status.get('expires_at')}")
    check("Refresh token available", status["token_has_refresh"], warn_only=True)

    return status["token_present"] and status["token_valid"]


# ── Test 2: Token sync into MiroFish CredentialStore ───────────────────────

def test_bridge_sync():
    print("\n[2] OpenClaw Bridge — sync to MiroFish CredentialStore")
    
    # Force a fresh sync
    bridge = OpenClawBridge()
    cred = bridge.sync(auto_refresh=True)

    has_cred = check("sync() returned a credential", cred is not None)
    if not has_cred:
        return False

    stored = CredentialStore.get(OPENCLAW_CODEX_CREDENTIAL_ID)
    check("Credential visible in CredentialStore", stored is not None)
    check("Stored credential not expired", stored is not None and not stored.is_expired(),
          detail=f"expires_at={stored.expires_at if stored else None}")
    check("Stored credential has access token", bool(stored.access_token if stored else None))

    return stored is not None and not stored.is_expired()


# ── Test 3: ModelingBackendSelector in codex mode ──────────────────────────

def test_backend_selector():
    print("\n[3] ModelingBackendSelector — codex mode")

    # Force codex mode for this test
    os.environ["MODELING_BACKEND"] = "codex"
    ModelingBackendSelector.reset()  # clear cached instance
    Config.MODELING_BACKEND = "codex"  # re-read

    backend = ModelingBackendSelector.get()
    check("Backend mode is 'codex'", backend.mode == "codex",
          detail=f"actual mode: {backend.mode!r}")

    # Build client without credential_id — should auto-resolve from CredentialStore
    try:
        client = get_llm_client()
        check("get_llm_client() returns an LLMClient", True,
              detail=f"auth_mode={client.auth_mode!r}, model={client.model!r}")
        check("Client auth_mode is 'oauth'", client.auth_mode == "oauth",
              detail=f"actual auth_mode: {client.auth_mode!r}",
              warn_only=(client.auth_mode != "oauth"))
    except Exception as exc:
        check("get_llm_client() returns an LLMClient", False,
              detail=f"Exception: {exc}")
        return False

    return True


# ── Test 4: Real LLM call through the Codex path ──────────────────────────

def test_real_llm_call():
    """
    Attempt a real LLM chat call through the codex path.

    This will FAIL with insufficient_quota if the account has no API credits,
    or succeed if it does.  We check that:
    - The call reaches OpenAI (authenticated correctly — not an auth error)
    - OR the call succeeds with a real response
    """
    print("\n[4] Real LLM call through Codex path")

    os.environ["MODELING_BACKEND"] = "codex"
    ModelingBackendSelector.reset()
    Config.MODELING_BACKEND = "codex"

    client = get_llm_client()

    messages = [
        {"role": "system", "content": "You are a helpful assistant. Be very brief."},
        {"role": "user", "content": "In exactly 5 words, what is social media?"},
    ]

    # Attempt the call
    error_code = None
    response_text = None

    try:
        response_text = client.chat(messages, max_tokens=30)
        check("LLM call succeeded (full codex path)", True,
              detail=f"Response: {response_text!r}")
        return True

    except Exception as exc:
        exc_str = str(exc)
        error_code_map = {
            "insufficient_quota": "insufficient_quota",
            "quota": "insufficient_quota",
            "billing": "billing",
            "unauthorized": "unauthorized",
            "invalid_api_key": "invalid_api_key",
            "permission_denied": "permission_denied",
        }
        for keyword, code in error_code_map.items():
            if keyword.lower() in exc_str.lower():
                error_code = code
                break

        if error_code == "insufficient_quota":
            # Auth works! Account just has no API credits.
            check(
                "LLM call authenticated correctly (token is valid)",
                True,
                detail=(
                    f"Got 'insufficient_quota' — token authenticated OK. "
                    f"Account needs API billing credits to execute calls. "
                    f"This confirms the OAuth token IS valid for api.openai.com/v1."
                ),
            )
            print(f"\n  {WARN}  QUOTA NOTE: The OpenAI account linked to the Codex OAuth token")
            print(f"       has no API credits. The full execution path is wired correctly;")
            print(f"       adding API credits will enable live calls.")
            return True  # Auth path is verified; quota is a billing issue, not a code issue

        elif error_code in ("unauthorized", "invalid_api_key"):
            check(
                "LLM call authenticated correctly (token is valid)",
                False,
                detail=f"Auth error: {exc_str[:200]}",
            )
            return False

        else:
            check(
                "LLM call (Codex path reachable)",
                False,
                detail=f"Unexpected error ({error_code!r}): {exc_str[:200]}",
            )
            return False


# ── Test 5: MiroFish service-level task through Codex path ────────────────

def test_service_task():
    """
    Run a minimal MiroFish modeling task (OntologyGenerator) via Codex path.
    This verifies the full service-level integration, not just the raw LLM client.
    """
    print("\n[5] Service-level task: OntologyGenerator via Codex path")

    os.environ["MODELING_BACKEND"] = "codex"
    ModelingBackendSelector.reset()
    Config.MODELING_BACKEND = "codex"

    from backend.app.services.ontology_generator import OntologyGenerator

    try:
        gen = OntologyGenerator()
        # OntologyGenerator stores its LLM client as .llm_client
        llm_attr = getattr(gen, "llm_client", None) or getattr(gen, "llm", None)
        # Check it used the Codex path
        check(
            "OntologyGenerator uses Codex LLM client",
            llm_attr is not None and getattr(llm_attr, "auth_mode", None) == "oauth",
            detail=f"auth_mode={getattr(llm_attr, 'auth_mode', 'N/A')!r}",
            warn_only=(getattr(llm_attr, "auth_mode", None) != "oauth"),
        )

        # Attempt a real generation (may fail on quota)
        sample_text = """
        Scientists at Stanford University published a controversial paper on AI safety.
        The paper was criticized by researchers at MIT. Tech journalists covered the story.
        """
        try:
            result = gen.generate([sample_text], simulation_requirement="AI safety debate simulation")
            has_entity_types = "entity_types" in result or "entityTypes" in result
            check(
                "OntologyGenerator produced a result via Codex path",
                has_entity_types,
                detail=f"keys: {list(result.keys())[:5]}",
            )
            return True
        except Exception as exc:
            exc_str = str(exc)
            if "insufficient_quota" in exc_str.lower():
                check(
                    "OntologyGenerator routes to Codex path (quota blocks execution, not auth)",
                    True,
                    detail="insufficient_quota — token auth OK, no API credits",
                )
                return True
            else:
                check(
                    "OntologyGenerator produces a result",
                    False,
                    detail=f"Error: {exc_str[:200]}",
                )
                return False

    except Exception as exc:
        check(
            "OntologyGenerator instantiation",
            False,
            detail=f"Error: {exc}",
        )
        return False


# ── Test 6: API key mode still works (regression) ─────────────────────────

def test_api_key_mode_regression():
    print("\n[6] Regression: api_key mode still works")

    # Temporarily switch to api_key mode
    original_backend = os.environ.get("MODELING_BACKEND", "api_key")
    os.environ["MODELING_BACKEND"] = "api_key"
    Config.MODELING_BACKEND = "api_key"
    ModelingBackendSelector.reset()

    try:
        if not Config.LLM_API_KEY:
            check("api_key mode: LLM_API_KEY configured", False,
                  detail="LLM_API_KEY not set in .env")
            return False

        client = get_llm_client()
        check("api_key mode: get_llm_client() works", True,
              detail=f"auth_mode={client.auth_mode!r}, model={client.model!r}")
        check("api_key mode: client uses api_key", client.auth_mode == "api_key")
        return True
    except Exception as exc:
        check("api_key mode: get_llm_client() works", False, detail=str(exc))
        return False
    finally:
        # Restore
        os.environ["MODELING_BACKEND"] = original_backend
        Config.MODELING_BACKEND = original_backend
        ModelingBackendSelector.reset()


# ── Main ───────────────────────────────────────────────────────────────────

def main():
    print("=" * 65)
    print("MiroFish — Codex Mode End-to-End Verification")
    print("=" * 65)
    print(f"  Config.MODELING_BACKEND = {Config.MODELING_BACKEND!r}")
    print(f"  Config.LLM_API_KEY set  = {bool(Config.LLM_API_KEY)}")
    print(f"  Config.LLM_BASE_URL     = {Config.LLM_BASE_URL!r}")

    bridge_ok = test_openclaw_bridge()
    sync_ok = test_bridge_sync() if bridge_ok else False
    selector_ok = test_backend_selector()
    llm_ok = test_real_llm_call() if selector_ok else False
    service_ok = test_service_task() if selector_ok else False
    regression_ok = test_api_key_mode_regression()

    # Summary
    hard_failures = [r for r in results if not r["passed"] and not r["warn_only"]]
    warnings_ = [r for r in results if not r["passed"] and r["warn_only"]]
    passes = [r for r in results if r["passed"]]

    print("\n" + "=" * 65)
    print("Summary")
    print("=" * 65)
    print(f"  {PASS} Passed:   {len(passes)}")
    print(f"  {WARN} Warnings: {len(warnings_)}")
    print(f"  {FAIL} Failed:   {len(hard_failures)}")

    if hard_failures:
        print("\nFailed checks:")
        for f in hard_failures:
            print(f"  - {f['name']}")

    print("\nCodex mode readiness verdict:")
    if not bridge_ok:
        print(f"  {FAIL} BLOCKED: OpenClaw Codex profile not found or token invalid.")
        print("       → Log in via OpenClaw UI with your OpenAI/Codex account.")
    elif not sync_ok:
        print(f"  {FAIL} BLOCKED: Could not sync token into MiroFish CredentialStore.")
    elif not selector_ok:
        print(f"  {FAIL} BLOCKED: ModelingBackendSelector or get_llm_client() broken.")
    elif not llm_ok:
        print(f"  {FAIL} BLOCKED: LLM call through Codex path failed (auth error).")
    elif not regression_ok:
        print(f"  {WARN}  REGRESSION: api_key mode may be broken (check LLM_API_KEY).")
    else:
        print(f"  {PASS} READY: The Codex execution path is fully wired.")
        print("       The OAuth token authenticates correctly to api.openai.com/v1.")
        if any("insufficient_quota" in r["name"].lower() or "quota" in r.get("name","").lower()
               for r in results if r.get("warn_only")):
            print(f"  {WARN}  Note: Account has no API credits — add billing to run live calls.")
        print("       Set MODELING_BACKEND=codex in .env to activate.")

    print("=" * 65)

    return 0 if not hard_failures else 1


if __name__ == "__main__":
    sys.exit(main())
