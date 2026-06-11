"""OAuth + token storage tests."""

import json
import os
from unittest.mock import MagicMock, patch

from app.config import Settings
from app.secret_store import apply_oauth_blob, load_persisted_oauth, save_oauth_blob, secret_manager_enabled
from app.oauth import render_persistence_failure_message
from app.token_store import is_cloud_deploy, persistence_mode, use_disk_persistence


def test_app_base_url_derives_oauth_redirect_uri():
    settings = Settings(app_base_url="https://my-service.run.app")
    assert settings.oauth_redirect_uri == "https://my-service.run.app/auth/gitlab/callback"


def test_explicit_oauth_redirect_uri_is_preserved():
    settings = Settings(
        app_base_url="https://my-service.run.app",
        oauth_redirect_uri="https://custom.example.com/auth/gitlab/callback",
    )
    assert settings.oauth_redirect_uri == "https://custom.example.com/auth/gitlab/callback"


def test_local_default_redirect_uri():
    settings = Settings()
    assert settings.oauth_redirect_uri == "http://localhost:8080/auth/gitlab/callback"


def test_cloud_deploy_detects_cloud_run():
    with patch.dict(os.environ, {"K_SERVICE": "gitlab-mcp-backend"}, clear=False):
        assert is_cloud_deploy() is True
        assert use_disk_persistence() is False


def test_persist_tokens_env_overrides_detection():
    with patch.dict(os.environ, {"K_SERVICE": "gitlab-mcp-backend", "PERSIST_TOKENS": "1"}, clear=False):
        assert is_cloud_deploy() is False
        assert use_disk_persistence() is True


def test_persistence_failure_message_does_not_expose_secrets():
    message = render_persistence_failure_message("secret_manager")
    assert "Credential persistence failed" in message
    assert "roles/secretmanager.admin" in message
    assert "GITLAB_TOKEN" not in message or "never shown" in message


def test_persistence_failure_message_for_environment_mode():
    message = render_persistence_failure_message("environment")
    assert "Credential persistence failed" in message
    assert "GOOGLE_CLOUD_PROJECT" in message


def test_secret_manager_enabled_on_cloud_run_with_project():
    env = {
        "K_SERVICE": "gitlab-mcp-backend",
        "GOOGLE_CLOUD_PROJECT": "my-project",
        "PERSIST_TOKENS": "0",
    }
    with patch.dict(os.environ, env, clear=True):
        assert secret_manager_enabled() is True
        assert persistence_mode() == "secret_manager"


def test_apply_oauth_blob_sets_runtime_env():
    with patch.dict(os.environ, {}, clear=True):
        apply_oauth_blob(
            {
                "access_token": "access-token",
                "refresh_token": "refresh-token",
                "client_id": "client-id",
                "client_secret": "client-secret",
            }
        )
        assert os.environ["GITLAB_TOKEN"] == "access-token"
        assert os.environ["GITLAB_REFRESH_TOKEN"] == "refresh-token"
        assert os.environ["OAUTH_CLIENT_ID"] == "client-id"
        assert os.environ["OAUTH_CLIENT_SECRET"] == "client-secret"


def test_load_persisted_oauth_reads_secret_manager():
    payload = {
        "access_token": "access-token",
        "refresh_token": "refresh-token",
        "client_id": "client-id",
    }
    mock_response = MagicMock()
    mock_response.payload.data.decode.return_value = json.dumps(payload)
    mock_client = MagicMock()
    mock_client.access_secret_version.return_value = mock_response

    env = {
        "K_SERVICE": "gitlab-mcp-backend",
        "GOOGLE_CLOUD_PROJECT": "my-project",
        "PERSIST_TOKENS": "0",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("app.secret_store._secret_manager_client", return_value=mock_client):
            assert load_persisted_oauth() is True
            assert os.environ["GITLAB_TOKEN"] == "access-token"


def test_save_oauth_blob_writes_secret_manager():
    mock_client = MagicMock()
    mock_client.get_secret.side_effect = Exception("404 not found")

    env = {
        "K_SERVICE": "gitlab-mcp-backend",
        "GOOGLE_CLOUD_PROJECT": "my-project",
        "PERSIST_TOKENS": "0",
    }
    with patch.dict(os.environ, env, clear=True):
        with patch("app.secret_store._secret_manager_client", return_value=mock_client):
            assert save_oauth_blob({"access_token": "token"}) is True
            mock_client.create_secret.assert_called_once()
            mock_client.add_secret_version.assert_called_once()
