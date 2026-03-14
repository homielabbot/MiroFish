"""
Modeling Backend Selector
=========================
Central abstraction for choosing how MiroFish talks to the LLM.

Two modes are supported:

    api_key  (default)
        Uses a directly-configured API key (LLM_API_KEY + LLM_BASE_URL).
        Compatible with OpenAI, Alibaba DashScope, Azure OpenAI, and any
        OpenAI-SDK-compatible provider.
        This is the stable, production-ready path.

    codex    (scaffolded — partial implementation)
        Intended to route LLM calls through an OpenAI/Codex OAuth token that
        the user has obtained by logging in with their OpenAI account.
        The token is stored in CredentialStore and resolved at call time.

        ⚠ PARTIAL IMPLEMENTATION STATUS ⚠
        ─────────────────────────────────
        • Token storage and resolution: IMPLEMENTED (via CredentialStore).
        • LLMClient construction from stored token: IMPLEMENTED.
        • Full OpenClaw / Codex runtime broker execution: NOT implemented.
          The current pass wires the OAuth token into a standard OpenAI SDK
          call, which will only succeed if the token grants access to
          api.openai.com/v1/chat/completions (real API quota, not ChatGPT
          web subscription).
        • Full OAuth PKCE login flow (browser redirect → token exchange):
          scaffolded in api/auth.py but blocked on OpenAI publishing a
          public OAuth App registration process.

        TODO (future pass):
        ─────────────────
        [ ] Wire the OpenClaw "openai-codex" OAuth provider for token
            acquisition (see docs/openai-oauth.md).
        [ ] Implement token refresh in CredentialStore.resolve() when
            refresh_token is present.
        [ ] Expose a /api/auth/codex/status endpoint that surfaces which
            backend is active and whether the stored token is valid.
        [ ] Consider rate-limit and quota-check middleware before dispatching
            calls in codex mode.

Usage
-----
    # Get an LLMClient for the currently configured backend:
    from app.services.modeling_backend import get_llm_client

    llm = get_llm_client()                   # uses MODELING_BACKEND env var
    llm = get_llm_client(credential_id="u1") # resolve codex token for user u1

    # Or use the selector explicitly:
    backend = ModelingBackendSelector.get()
    print(backend.mode)          # "api_key" | "codex"
    client = backend.build_client(credential_id="u1")
"""

from __future__ import annotations

import logging
from typing import Optional

from ..config import Config
from ..utils.llm_client import LLMClient
from .llm_credential_store import CredentialStore

logger = logging.getLogger("mirofish.modeling_backend")


# ---------------------------------------------------------------------------
# ModelingBackend — immutable value object
# ---------------------------------------------------------------------------


class ModelingBackend:
    """
    Describes and constructs LLMClient instances for one backend mode.

    Attributes
    ----------
    mode : str
        "api_key" or "codex".
    """

    def __init__(self, mode: str) -> None:
        if mode not in ("api_key", "codex"):
            raise ValueError(
                f"Unknown MODELING_BACKEND {mode!r}. "
                "Valid values: 'api_key', 'codex'."
            )
        self.mode = mode

    # ------------------------------------------------------------------
    # Client factory
    # ------------------------------------------------------------------

    def build_client(self, credential_id: Optional[str] = None) -> LLMClient:
        """
        Build an LLMClient for this backend mode.

        Parameters
        ----------
        credential_id:
            When mode == "codex", the OAuth credential_id to look up.
            If omitted in codex mode, falls back to the most-recently-stored
            non-expired OAuth credential, then finally to api_key mode.

        Returns
        -------
        LLMClient ready to use.
        """
        if self.mode == "api_key":
            return LLMClient()  # reads LLM_API_KEY / LLM_BASE_URL / LLM_MODEL_NAME

        # --- codex mode ---
        # Resolve the best available OAuth credential.
        resolved = CredentialStore.resolve(
            credential_id=credential_id,
            prefer_oauth=True,
        )

        if resolved.mode == "oauth":
            logger.info(
                f"[ModelingBackend] codex mode — using OAuth credential "
                f"{resolved.credential_id!r}"
            )
        else:
            # No valid OAuth token found; fell back to api_key
            logger.warning(
                "[ModelingBackend] codex mode requested but no valid OAuth "
                "token found. Falling back to api_key mode. "
                "Store a Codex/OpenAI OAuth token via "
                "POST /api/auth/openai/credential."
            )

        return LLMClient.from_resolved(resolved)

    def __repr__(self) -> str:
        return f"ModelingBackend(mode={self.mode!r})"


# ---------------------------------------------------------------------------
# ModelingBackendSelector — reads MODELING_BACKEND env var
# ---------------------------------------------------------------------------


class ModelingBackendSelector:
    """
    Singleton-style accessor for the globally configured ModelingBackend.

    The backend is determined by the MODELING_BACKEND environment variable
    (loaded through Config).  The instance is cached after first call.
    """

    _cached: Optional[ModelingBackend] = None

    @classmethod
    def get(cls) -> ModelingBackend:
        """Return the globally configured ModelingBackend (cached)."""
        if cls._cached is None:
            cls._cached = ModelingBackend(Config.MODELING_BACKEND)
            logger.info(
                f"[ModelingBackendSelector] active mode: {cls._cached.mode!r}"
            )
        return cls._cached

    @classmethod
    def reset(cls) -> None:
        """
        Clear the cached backend.

        Useful in tests or when MODELING_BACKEND has been changed at runtime.
        """
        cls._cached = None


# ---------------------------------------------------------------------------
# Convenience helper
# ---------------------------------------------------------------------------


def get_llm_client(credential_id: Optional[str] = None) -> LLMClient:
    """
    Convenience function: return an LLMClient for the active modeling backend.

    This is the preferred entry-point for services that need an LLM client.
    It respects the MODELING_BACKEND env var transparently.

    Parameters
    ----------
    credential_id:
        When MODELING_BACKEND=codex, the OAuth credential_id to look up.
        Ignored in api_key mode.

    Examples
    --------
    # Simplest usage (api_key mode or codex depending on env):
        llm = get_llm_client()
        result = llm.chat([{"role": "user", "content": "Hello"}])

    # With a per-user credential (codex mode):
        llm = get_llm_client(credential_id=current_user_id)
        result = llm.chat_json(messages)
    """
    return ModelingBackendSelector.get().build_client(credential_id=credential_id)
