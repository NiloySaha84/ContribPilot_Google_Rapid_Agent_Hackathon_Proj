"""OAuth blob in Google Secret Manager — survives Cloud Run restarts."""

from __future__ import annotations

import json
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)


def get_gcp_project_id() -> str:
    return (
        os.getenv("GCP_PROJECT_ID")
        or os.getenv("GOOGLE_CLOUD_PROJECT")
        or os.getenv("GCLOUD_PROJECT")
        or ""
    )


def get_oauth_secret_name() -> str:
    return os.getenv("OAUTH_SECRET_NAME") or os.getenv("K_SERVICE") or "gitlab-mcp-oauth"


def secret_manager_enabled() -> bool:
    from .token_store import is_cloud_deploy

    return is_cloud_deploy() and bool(get_gcp_project_id())


def apply_oauth_blob(data: dict[str, Any]) -> None:
    from .token_store import set_gitlab_refresh_token, set_gitlab_token

    access_token = data.get("access_token") or data.get("gitlab_token")
    if isinstance(access_token, str) and access_token:
        set_gitlab_token(access_token)

    refresh_token = data.get("refresh_token") or data.get("gitlab_refresh_token")
    if isinstance(refresh_token, str) and refresh_token:
        set_gitlab_refresh_token(refresh_token)

    client_id = data.get("client_id") or data.get("oauth_client_id")
    if isinstance(client_id, str) and client_id:
        os.environ["OAUTH_CLIENT_ID"] = client_id

    client_secret = data.get("client_secret") or data.get("oauth_client_secret")
    if isinstance(client_secret, str) and client_secret:
        os.environ["OAUTH_CLIENT_SECRET"] = client_secret

    redirect_uri = data.get("redirect_uri")
    if isinstance(redirect_uri, str) and redirect_uri:
        os.environ["OAUTH_REDIRECT_URI"] = redirect_uri


def load_oauth_blob() -> dict[str, Any]:
    if not secret_manager_enabled():
        return {}

    project_id = get_gcp_project_id()
    secret_name = get_oauth_secret_name()
    client = _secret_manager_client()
    resource = f"projects/{project_id}/secrets/{secret_name}/versions/latest"

    try:
        response = client.access_secret_version(request={"name": resource})
    except Exception as exc:
        if _is_not_found(exc):
            return {}
        logger.warning("Failed to load OAuth credentials from Secret Manager: %s", exc)
        return {}

    try:
        return json.loads(response.payload.data.decode("utf-8"))
    except json.JSONDecodeError as exc:
        logger.warning("OAuth secret payload is not valid JSON: %s", exc)
        return {}


def save_oauth_blob(data: dict[str, Any]) -> bool:
    if not secret_manager_enabled():
        return False

    project_id = get_gcp_project_id()
    secret_name = get_oauth_secret_name()
    client = _secret_manager_client()
    parent = f"projects/{project_id}/secrets/{secret_name}"

    try:
        _ensure_secret_exists(client, project_id, secret_name)
        client.add_secret_version(
            request={
                "parent": parent,
                "payload": {"data": json.dumps(data, indent=2).encode("utf-8")},
            }
        )
        logger.info("Saved OAuth credentials to Secret Manager secret %s", secret_name)
        return True
    except Exception as exc:
        logger.error("Failed to save OAuth credentials to Secret Manager: %s", exc)
        return False


def load_persisted_oauth() -> bool:
    """Pull OAuth creds from Secret Manager into os.environ on startup."""
    data = load_oauth_blob()
    if not data:
        return False
    apply_oauth_blob(data)
    return True


def registration_to_oauth_blob(registration: dict[str, Any]) -> dict[str, Any]:
    from .token_store import get_gitlab_refresh_token, get_gitlab_token

    blob = dict(registration)
    access_token = get_gitlab_token() or blob.get("access_token")
    if access_token:
        blob["access_token"] = access_token
    refresh_token = get_gitlab_refresh_token() or blob.get("refresh_token")
    if refresh_token:
        blob["refresh_token"] = refresh_token
    return blob


def _secret_manager_client():
    from google.cloud import secretmanager

    return secretmanager.SecretManagerServiceClient()


def _ensure_secret_exists(client: Any, project_id: str, secret_name: str) -> None:
    resource = f"projects/{project_id}/secrets/{secret_name}"
    try:
        client.get_secret(request={"name": resource})
        return
    except Exception as exc:
        if not _is_not_found(exc):
            raise

    client.create_secret(
        request={
            "parent": f"projects/{project_id}",
            "secret_id": secret_name,
            "secret": {"replication": {"automatic": {}}},
        }
    )


def _is_not_found(exc: Exception) -> bool:
    if exc.__class__.__name__ == "NotFound":
        return True
    message = str(exc).upper()
    return "NOT FOUND" in message or "404" in message
