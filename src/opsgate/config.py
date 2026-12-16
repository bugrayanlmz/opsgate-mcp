from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """MCP server settings. Read from environment variables with the `OPSGATE_` prefix (.env supported)."""

    model_config = SettingsConfigDict(env_prefix="OPSGATE_", env_file=".env", extra="ignore")

    database_url: str = Field(description="Connection URL for the read-only role (mcp_reader).")
    db_schema: str = Field("shop", description="Schema exposed to the LLM.")
    default_max_rows: int = Field(100, ge=1, description="Default row limit for run_sql_query.")
    hard_max_rows: int = Field(1000, ge=1, description="Highest row limit a client can request.")
    statement_timeout_ms: int = Field(5000, ge=100, description="Time limit for a single query.")
    pool_max_size: int = Field(5, ge=1)

    @model_validator(mode="after")
    def _check_limits(self) -> "Settings":
        if self.default_max_rows > self.hard_max_rows:
            raise ValueError("default_max_rows cannot be greater than hard_max_rows")
        return self
