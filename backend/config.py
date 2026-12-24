"""Settings from environment variables or the .env file in the project root."""

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="KAVALAN_", env_file=ROOT / ".env", extra="ignore",
        hide_input_in_errors=True)  # never print passwords or keys at startup

    database_url: SecretStr
    hmac_secret: SecretStr = Field(min_length=32)
    # Officers can only link case folders that are inside one of these.
    evidence_roots: list[Path] = [ROOT / "evidence_demo"]
    # Generated documents go here, never into an evidence folder.
    output_root: Path = ROOT / "output"
    max_file_mb: int = Field(default=200, ge=1)
    frontend_origins: list[str] = ["http://localhost:5173"]
    allowed_hosts: list[str] = ["localhost", "127.0.0.1"]
    session_hours: int = Field(default=12, ge=1, le=24)  # then a full login is needed
    max_failed_logins: int = 5
    failed_login_window_minutes: int = 15
    bcrypt_rounds: int = Field(default=12, ge=4, le=16)
    cookie_secure: bool = False  # set true only if served over HTTPS

    # Local language model. These names have no KAVALAN_ prefix.
    ollama_url: str = Field("http://localhost:11434", validation_alias="OLLAMA_URL")
    ollama_model: str = Field("qwen2.5:7b", min_length=1, validation_alias="OLLAMA_MODEL")
    ollama_timeout_seconds: int = Field(180, ge=5, le=900, validation_alias="OLLAMA_TIMEOUT_SECONDS")
    ollama_mock: bool = Field(False, validation_alias="OLLAMA_MOCK")

    @field_validator("ollama_url")
    @classmethod
    def _only_this_computer(cls, url: str) -> str:
        parts = urlsplit(url)
        if (parts.scheme != "http" or parts.hostname not in ("localhost", "127.0.0.1", "::1")
                or parts.username or parts.path.strip("/") or parts.query):
            raise ValueError("must be this computer, such as http://localhost:11434")
        return url.rstrip("/")

    @field_validator("evidence_roots")
    @classmethod
    def _resolve_roots(cls, roots: list[Path]) -> list[Path]:
        if not roots or not all(root.is_absolute() for root in roots):
            raise ValueError("give at least one absolute folder path")
        return [root.resolve() for root in roots]

    @model_validator(mode="after")
    def _keep_output_outside_evidence(self) -> "Settings":
        self.output_root = self.output_root.resolve()
        for root in self.evidence_roots:
            if self.output_root.is_relative_to(root) or root.is_relative_to(self.output_root):
                raise ValueError("output_root and evidence_roots must not contain each other")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
