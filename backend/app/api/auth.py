"""
OpenAI Auth API
===============
Endpoints for managing the two OpenAI authentication modes:

  Mode A — API Key   (env-var: LLM_API_KEY)
  Mode B — OAuth     (stored in CredentialStore)

Endpoints
---------
GET  /api/auth/openai/status
    Return the current auth configuration (which mode(s) are active,
    whether an API key is set, and how many OAuth credentials are stored).

POST /api/auth/openai/credential
    Store or update an OAuth credential (access_token / refresh_token).
    This is the endpoint a future OAuth callback handler would POST to
    after completing the Authorization Code flow.

    Body (JSON):
        {
            "credential_id":  "user_abc",      // required; user/session id
            "access_token":   "sk-...",        // required
            "refresh_token":  "rt-...",        // optional
            "expires_in":     3600,            // optional; seconds until expiry
            "label":          "My OpenAI"      // optional; display name
        }

GET  /api/auth/openai/credential/<credential_id>
    Return metadata for a stored credential (token itself is redacted).

DELETE /api/auth/openai/credential/<credential_id>
    Remove a stored credential.

GET  /api/auth/openai/credentials
    List all stored credentials (tokens redacted).

POST /api/auth/openai/resolve
    Debug/test endpoint: resolve which credential would be used given a
    credential_id and optional prefer_oauth flag.

---
Future work (full OAuth UX)
---------------------------
The full "OpenAI Login" OAuth 2.0 Authorization Code flow requires:

  1. GET  /api/auth/openai/login
       Redirect user to https://openai.com/oauth/authorize with:
         client_id, redirect_uri, scope, state, code_challenge (PKCE)

  2. GET  /api/auth/openai/callback?code=...&state=...
       Exchange code → tokens via POST https://openai.com/oauth/token
       Then call CredentialStore.upsert(OAuthCredential(...)).

  3. Token refresh:
       When access_token is expired, use refresh_token to call
       https://openai.com/oauth/token with grant_type=refresh_token.

These stubs are left as TODO comments below to make follow-up wiring easy.
"""

import time
from flask import Blueprint, jsonify, request

from ..config import Config
from ..services.llm_credential_store import CredentialStore, OAuthCredential
from ..utils.logger import get_logger

logger = get_logger("mirofish.api.auth")

auth_bp = Blueprint("auth", __name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _redact(token: str) -> str:
    """Return a partially redacted token string safe for API responses."""
    if not token or len(token) < 8:
        return "***"
    return token[:4] + "..." + token[-4:]


def _credential_to_public(cred: OAuthCredential) -> dict:
    """Return a public-safe dict for a credential (token redacted)."""
    return {
        "credential_id": cred.credential_id,
        "label": cred.label,
        "access_token_preview": _redact(cred.access_token),
        "has_refresh_token": bool(cred.refresh_token),
        "expires_at": cred.expires_at,
        "is_expired": cred.is_expired(),
        "created_at": cred.created_at,
        "updated_at": cred.updated_at,
    }


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@auth_bp.route("/openai/status", methods=["GET"])
def openai_status():
    """
    Return the current OpenAI auth configuration.

    Response:
        {
            "api_key_mode": {
                "enabled": true,
                "api_key_preview": "sk-...xxxx",
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini"
            },
            "oauth_mode": {
                "enabled": false,
                "credential_count": 0
            },
            "active_mode": "api_key"   // or "oauth" or "none"
        }
    """
    api_key = Config.LLM_API_KEY
    oauth_creds = CredentialStore.list_all()
    valid_oauth = [c for c in oauth_creds if not c.is_expired()]

    api_key_mode = {
        "enabled": bool(api_key),
        "api_key_preview": _redact(api_key) if api_key else None,
        "base_url": Config.LLM_BASE_URL,
        "model": Config.LLM_MODEL_NAME,
    }

    oauth_mode = {
        "enabled": bool(valid_oauth),
        "credential_count": len(oauth_creds),
        "valid_credential_count": len(valid_oauth),
    }

    if api_key:
        active_mode = "api_key"
    elif valid_oauth:
        active_mode = "oauth"
    else:
        active_mode = "none"

    return jsonify(
        {
            "success": True,
            "data": {
                "api_key_mode": api_key_mode,
                "oauth_mode": oauth_mode,
                "active_mode": active_mode,
                "note": (
                    "api_key mode is preferred for background/unattended jobs. "
                    "oauth mode can be used for interactive user-scoped calls."
                ),
            },
        }
    )


@auth_bp.route("/openai/credential", methods=["POST"])
def upsert_credential():
    """
    Store or update an OAuth credential.

    This endpoint is called either:
      a) Manually by the user (paste an access token they obtained elsewhere).
      b) By the OAuth callback handler (future: /api/auth/openai/callback).

    Body (JSON):
        credential_id   string  required
        access_token    string  required
        refresh_token   string  optional
        expires_in      int     optional  (seconds from now)
        label           string  optional
    """
    body = request.get_json(silent=True) or {}

    credential_id = body.get("credential_id", "").strip()
    access_token = body.get("access_token", "").strip()

    if not credential_id:
        return jsonify({"success": False, "error": "credential_id is required"}), 400
    if not access_token:
        return jsonify({"success": False, "error": "access_token is required"}), 400

    expires_in = body.get("expires_in")
    expires_at = (time.time() + float(expires_in)) if expires_in else 0.0

    cred = OAuthCredential(
        credential_id=credential_id,
        access_token=access_token,
        refresh_token=body.get("refresh_token") or None,
        expires_at=expires_at,
        label=body.get("label", "OpenAI OAuth"),
    )

    stored = CredentialStore.upsert(cred)
    logger.info(f"OAuth credential stored: {credential_id!r}")

    return jsonify(
        {
            "success": True,
            "data": _credential_to_public(stored),
        }
    )


@auth_bp.route("/openai/credential/<credential_id>", methods=["GET"])
def get_credential(credential_id: str):
    """Return metadata for a stored credential (token redacted)."""
    cred = CredentialStore.get(credential_id)
    if cred is None:
        return jsonify({"success": False, "error": "Credential not found"}), 404

    return jsonify({"success": True, "data": _credential_to_public(cred)})


@auth_bp.route("/openai/credential/<credential_id>", methods=["DELETE"])
def delete_credential(credential_id: str):
    """Remove a stored credential."""
    existed = CredentialStore.delete(credential_id)
    if not existed:
        return jsonify({"success": False, "error": "Credential not found"}), 404

    return jsonify({"success": True, "message": f"Credential {credential_id!r} deleted"})


@auth_bp.route("/openai/credentials", methods=["GET"])
def list_credentials():
    """List all stored credentials (tokens redacted)."""
    creds = CredentialStore.list_all()
    return jsonify(
        {
            "success": True,
            "data": [_credential_to_public(c) for c in creds],
            "total": len(creds),
        }
    )


@auth_bp.route("/openai/resolve", methods=["POST"])
def resolve_credential():
    """
    Debug/test endpoint: resolve which credential would be used.

    Body (JSON):
        credential_id   string   optional
        prefer_oauth    bool     optional (default false)
    """
    body = request.get_json(silent=True) or {}
    credential_id = body.get("credential_id") or None
    prefer_oauth = bool(body.get("prefer_oauth", False))

    try:
        resolved = CredentialStore.resolve(
            credential_id=credential_id,
            prefer_oauth=prefer_oauth,
        )
    except ValueError as exc:
        return jsonify({"success": False, "error": str(exc)}), 400

    return jsonify(
        {
            "success": True,
            "data": {
                "mode": resolved.mode,
                "api_key_preview": _redact(resolved.api_key),
                "base_url": resolved.base_url,
                "model": resolved.model,
                "credential_id": resolved.credential_id,
            },
        }
    )


# ---------------------------------------------------------------------------
# TODO: Full OAuth 2.0 PKCE flow stubs
# ---------------------------------------------------------------------------
# These routes are scaffolded but not implemented.  A future PR should fill
# them in with the actual OpenAI OAuth endpoints once OpenAI publishes a
# stable public OAuth spec / client registration process.
#
# @auth_bp.route("/openai/login", methods=["GET"])
# def openai_login():
#     """
#     Redirect user to OpenAI's OAuth authorization URL.
#
#     Query params:
#         redirect_uri  string  where to send the user after auth
#         user_id       string  included as `state` for CSRF protection
#
#     TODO:
#         OPENAI_CLIENT_ID = Config.OPENAI_CLIENT_ID
#         OPENAI_AUTH_URL  = "https://openai.com/oauth/authorize"
#         scope            = "openai.model.request"
#         state            = sign(user_id)
#         code_challenge   = PKCE challenge
#     """
#     raise NotImplementedError("OpenAI OAuth login not yet implemented")
#
#
# @auth_bp.route("/openai/callback", methods=["GET"])
# def openai_callback():
#     """
#     Handle the OAuth callback from OpenAI.
#
#     Query params: code, state
#
#     TODO:
#         1. Verify state (CSRF)
#         2. POST to https://openai.com/oauth/token with code + code_verifier
#         3. Parse access_token, refresh_token, expires_in
#         4. CredentialStore.upsert(OAuthCredential(...))
#         5. Redirect user back to frontend
#     """
#     raise NotImplementedError("OpenAI OAuth callback not yet implemented")
