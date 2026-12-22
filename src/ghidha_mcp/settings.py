"""Configuration. Environment variables win over `~/.ghidha-mcp/.env`; every name starts with MCP_."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self

from pydantic import AliasChoices, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

HOSTED_FIRECRAWL = "https://api.firecrawl.dev"


def home_dir() -> Path:
    return Path(os.environ.get("MCP_HOME") or Path.home() / ".ghidha-mcp")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MCP_", extra="ignore", env_ignore_empty=True, populate_by_name=True)

    env: Literal["local", "azure"] = "local"
    home: Path = Field(default_factory=home_dir)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Firecrawl
    firecrawl_enabled: bool = True
    firecrawl_base_url: str = HOSTED_FIRECRAWL
    # local only; in Azure the key is read from Key Vault
    firecrawl_api_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("MCP_FIRECRAWL_API_KEY", "FIRECRAWL_API_KEY", "FIRECRAWL_API")
    )
    firecrawl_check_prompt_injection: bool = True
    firecrawl_redact_pii: bool = False  # 4 more credits per page and PDF page; the sources are public law
    # What the Firecrawl plan allows. These fit the Free plan; raise them with a paid one.
    firecrawl_requests_per_minute: int = Field(default=10, ge=1)
    firecrawl_at_once: int = Field(default=2, ge=1)
    allowlist_path: Path | None = None  # default: the allowlist packaged with this release
    guard_resolve_dns: bool | None = None  # default: on when Firecrawl is self-hosted

    # Budgets
    web_credits_daily: int = Field(default=500, ge=0)
    web_credits_monthly: int = Field(default=8000, ge=0)
    fetch_cache_hours: int = Field(default=24, ge=0, le=168)
    watch_concurrency: int = Field(default=2, ge=1, le=10)
    watch_pages_per_jurisdiction: int = Field(default=25, ge=1, le=200)

    # GHIDHA's reviewed corpus in Azure AI Search, read with the same embedding model it was indexed with
    search_endpoint: str | None = None
    search_index: str = "legal-corpus,legal-corpus-2026-12-21"  # tried in order: the alias, then the version
    embedding_endpoint: str | None = None
    embedding_deployment: str = "embedding"
    embedding_dimensions: int = 3072

    # GHIDHA
    ghidha_api_url: str | None = None
    ghidha_api_audience: str | None = None  # e.g. api://<GHIDHA API app id>

    # Azure
    azure_client_id: str | None = Field(default=None, validation_alias="AZURE_CLIENT_ID")
    azure_tenant_id: str | None = None  # laptop: when `az login` defaults to another tenant
    azure_openai_endpoint: str | None = None  # https://<account>.openai.azure.com
    azure_openai_deployment: str | None = None
    content_safety_endpoint: str | None = None
    key_vault_url: str | None = None
    storage_account_url: str | None = None
    storage_container: str = "snapshots"
    postgres_host: str | None = None
    postgres_database: str = "ghidha_mcp"
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None  # tests only; Azure uses an Entra token
    redis_host: str | None = None
    redis_port: int = 10000
    redis_principal_id: str | None = None
    applicationinsights_connection_string: str | None = None

    # HTTP server
    http_host: str = "127.0.0.1"
    http_port: int = 8000
    public_url: str = "http://127.0.0.1:8000/mcp"  # what clients call; the OAuth resource identifier
    allowed_hosts: str = ""  # comma-separated Host values
    allowed_origins: str = ""  # comma-separated Origin values
    entra_tenant_id: str | None = None
    entra_client_id: str | None = None
    entra_scope_prefix: str | None = None  # default api://<entra_client_id>
    service_tenant_id: str = "local"  # tenant the watcher job acts for

    @model_validator(mode="after")
    def _azure_is_complete(self) -> Self:
        """Production fails at startup, not on the first request."""
        if self.env == "azure":
            needed = (
                "key_vault_url", "storage_account_url", "postgres_host", "postgres_user",
                "entra_tenant_id", "entra_client_id", "allowed_hosts",
            )  # fmt: skip
            missing = [f"MCP_{name.upper()}" for name in needed if not getattr(self, name)]
            if missing:
                raise ValueError(f"MCP_ENV=azure needs: {', '.join(missing)}")
            if self.firecrawl_api_key or self.postgres_password:
                raise ValueError("Secrets must not be passed as settings in Azure; use Key Vault and Entra ID")
        return self

    @property
    def self_hosted_firecrawl(self) -> bool:
        return self.firecrawl_base_url.rstrip("/") != HOSTED_FIRECRAWL

    @property
    def scope_prefix(self) -> str:
        return (self.entra_scope_prefix or f"api://{self.entra_client_id}").rstrip("/")

    @property
    def host_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]

    @property
    def origin_list(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    # Later files win: a checkout's own .env, then the user's.
    checkout = Path(__file__).resolve().parents[2]
    files = [checkout / ".env"] if (checkout / "pyproject.toml").exists() else []
    return Settings(_env_file=[*files, home_dir() / ".env"])  # type: ignore[call-arg]
