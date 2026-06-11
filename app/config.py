"""App settings — loaded from env / .env via pydantic."""

from functools import lru_cache
from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    gitlab_base_url: str = "https://gitlab.com"
    gitlab_token: str = ""
    gitlab_refresh_token: str = ""
    mcp_auth_token: str = ""
    mcp_server_version: str = "1.0.0"
    request_timeout: float = 15.0
    port: int = 8080
    app_base_url: str = ""
    oauth_client_name: str = "Hackathon MCP Backend"
    oauth_client_id: str = ""
    oauth_client_secret: str = ""
    oauth_redirect_uri: str = ""
    oauth_scope: str = "mcp"
    gcp_project_id: str = ""
    oauth_secret_name: str = ""

    @model_validator(mode="after")
    def derive_oauth_redirect_uri(self) -> Self:
        if not self.oauth_redirect_uri:
            if self.app_base_url:
                self.oauth_redirect_uri = (
                    f"{self.app_base_url.rstrip('/')}/auth/gitlab/callback"
                )
            else:
                self.oauth_redirect_uri = "http://localhost:8080/auth/gitlab/callback"
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
