from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """MCP server ayarları. Ortam değişkenleri `OPSGATE_` önekiyle okunur (.env desteklenir)."""

    model_config = SettingsConfigDict(env_prefix="OPSGATE_", env_file=".env", extra="ignore")

    database_url: str = Field(description="Salt okuma rolüyle (mcp_reader) bağlantı adresi.")
    db_schema: str = Field("shop", description="LLM'e açılan şema.")
    default_max_rows: int = Field(100, ge=1, description="run_sql_query için varsayılan satır sınırı.")
    hard_max_rows: int = Field(1000, ge=1, description="İstemcinin isteyebileceği en yüksek satır sınırı.")
    statement_timeout_ms: int = Field(5000, ge=100, description="Tek sorgu için süre sınırı.")
    pool_max_size: int = Field(5, ge=1)

    @model_validator(mode="after")
    def _check_limits(self) -> "Settings":
        if self.default_max_rows > self.hard_max_rows:
            raise ValueError("default_max_rows, hard_max_rows değerinden büyük olamaz")
        return self
