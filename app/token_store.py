"""Token + OAuth client persistence — .env on laptop, Secret Manager on Cloud Run."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = PROJECT_ROOT / ".env"
OAUTH_CLIENT_FILE = PROJECT_ROOT / ".gitlab_oauth.json"

_runtime_token: Optional[str] = None


def is_cloud_deploy() -> bool:
    """True on Cloud Run, or when PERSIST_TOKENS=0 forces cloud-style storage."""
    persist_tokens = os.getenv("PERSIST_TOKENS", "").lower()
    if persist_tokens in {"0", "false", "no"}:
        return True
    if persist_tokens in {"1", "true", "yes"}:
        return False
    return bool(os.getenv("K_SERVICE") or os.getenv("K_REVISION") or os.getenv("CLOUD_RUN_JOB"))


def use_disk_persistence() -> bool:
    return not is_cloud_deploy()


def persistence_mode() -> str:
    from .secret_store import secret_manager_enabled

    if secret_manager_enabled():
        return "secret_manager"
    if is_cloud_deploy():
        return "environment"
    return "disk"


def get_gitlab_token() -> str:
    if _runtime_token:
        return _runtime_token
    token = os.getenv("GITLAB_TOKEN", "")
    if token:
        return token
    if use_disk_persistence() and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.startswith("GITLAB_TOKEN="):
                value = line.split("=", 1)[1].strip()
                if value and not value.startswith("glpat-xxxxxxxx"):
                    return value
    return ""


def get_gitlab_refresh_token() -> str:
    refresh_token = os.getenv("GITLAB_REFRESH_TOKEN", "")
    if refresh_token:
        return refresh_token
    if use_disk_persistence():
        registration = _load_oauth_client_file()
        token = registration.get("refresh_token")
        if isinstance(token, str) and token:
            return token
    return ""


def set_gitlab_token(token: str) -> None:
    global _runtime_token
    _runtime_token = token
    os.environ["GITLAB_TOKEN"] = token
    if use_disk_persistence():
        _write_env_value("GITLAB_TOKEN", token)


def set_gitlab_refresh_token(refresh_token: str) -> None:
    os.environ["GITLAB_REFRESH_TOKEN"] = refresh_token
    if use_disk_persistence():
        _write_env_value("GITLAB_REFRESH_TOKEN", refresh_token)


def load_oauth_client() -> dict[str, Any]:
    registration = _load_oauth_client_file()
    env_client_id = os.getenv("OAUTH_CLIENT_ID", "")
    env_client_secret = os.getenv("OAUTH_CLIENT_SECRET", "")

    if env_client_id:
        registration["client_id"] = env_client_id
    if env_client_secret:
        registration["client_secret"] = env_client_secret

    refresh_token = os.getenv("GITLAB_REFRESH_TOKEN", "")
    if refresh_token:
        registration["refresh_token"] = refresh_token

    access_token = os.getenv("GITLAB_TOKEN", "")
    if access_token:
        registration["access_token"] = access_token

    redirect_uri = os.getenv("OAUTH_REDIRECT_URI", "")
    if redirect_uri:
        registration["redirect_uri"] = redirect_uri
    elif is_cloud_deploy():
        from .secret_store import load_oauth_blob

        blob = load_oauth_blob()
        stored_redirect = blob.get("redirect_uri")
        if isinstance(stored_redirect, str) and stored_redirect:
            registration["redirect_uri"] = stored_redirect

    return registration


def save_oauth_client(data: dict[str, Any]) -> bool:
    client_id = data.get("client_id")
    if isinstance(client_id, str) and client_id:
        os.environ["OAUTH_CLIENT_ID"] = client_id

    client_secret = data.get("client_secret")
    if isinstance(client_secret, str) and client_secret:
        os.environ["OAUTH_CLIENT_SECRET"] = client_secret

    refresh_token = data.get("refresh_token")
    if isinstance(refresh_token, str) and refresh_token:
        set_gitlab_refresh_token(refresh_token)

    saved_to_disk = False
    if use_disk_persistence():
        OAUTH_CLIENT_FILE.write_text(
            json.dumps(data, indent=2) + "\n",
            encoding="utf-8",
        )
        saved_to_disk = True

    saved_to_secret_manager = False
    if is_cloud_deploy():
        from .secret_store import registration_to_oauth_blob, save_oauth_blob

        saved_to_secret_manager = save_oauth_blob(registration_to_oauth_blob(data))

    return saved_to_disk or saved_to_secret_manager


def _load_oauth_client_file() -> dict[str, Any]:
    if not OAUTH_CLIENT_FILE.exists():
        return {}
    return json.loads(OAUTH_CLIENT_FILE.read_text(encoding="utf-8"))


def _write_env_value(key: str, value: str) -> None:
    lines: list[str] = []
    found = False

    if ENV_FILE.exists():
        lines = ENV_FILE.read_text(encoding="utf-8").splitlines()

    pattern = re.compile(rf"^{re.escape(key)}=")
    for index, line in enumerate(lines):
        if pattern.match(line):
            lines[index] = f"{key}={value}"
            found = True
            break

    if not found:
        lines.append(f"{key}={value}")

    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.environ[key] = value
