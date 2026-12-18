from pathlib import Path

from pydantic import AnyHttpUrl
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Read from the process environment only (docker compose passes it via `env_file`)."""

    model_config = SettingsConfigDict(extra="ignore")

    telegram_api_id: int = 0
    telegram_api_hash: str = ""
    # Public HTTPS origin the MCP clients reach, e.g. https://tg.example.com (the server is at <public_url>/mcp).
    public_url: AnyHttpUrl = AnyHttpUrl("http://localhost:8000")
    # OAuth clients may only redirect here (FastMCP patterns, `*` = any port). Set as a JSON list to add clients.
    allowed_redirect_uris: list[str] = ["https://claude.ai/api/mcp/auth_callback",
                                        "https://claude.com/api/mcp/auth_callback",
                                        "http://localhost:*", "http://127.0.0.1:*"]
    # Messages mentioning a password ("pass", "парол") come back with their id but without text.
    hide_secret_messages: bool = True
    host: str = "127.0.0.1"
    port: int = 8000
    # Users DB, OAuth tokens and Telethon sessions: mount it as a volume, keep it out of the repo.
    data_dir: Path = Path("data")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "users.db"

    def session_path(self, user: str) -> Path:
        """Telethon appends `.session` to this path."""
        return self.data_dir / "sessions" / user


settings: Settings = Settings()
