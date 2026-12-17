"""Application settings, loaded from environment variables and an optional .env file."""

import json
from functools import lru_cache
from typing import Any

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,  # never echo secrets in startup errors
    )

    openai_api_key: SecretStr = Field(min_length=1)
    google_sheets_credentials_json: SecretStr = Field(min_length=1)
    spreadsheet_id: str = Field(min_length=1)
    slack_webhook_url: SecretStr | None = None

    webhook_secret: SecretStr | None = None
    openai_model: str = "gpt-4o-mini"
    # Any OpenAI-compatible endpoint. Blank = OpenAI. Not named OPENAI_BASE_URL because
    # the OpenAI SDK reads that itself and treats an empty value as a real URL.
    llm_base_url: str | None = None
    demo_page: bool = False
    worksheet_name: str = "Leads"
    openai_timeout_seconds: float = Field(default=30.0, gt=0)
    sheets_timeout_seconds: float = Field(default=20.0, gt=0)
    slack_timeout_seconds: float = Field(default=5.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=2)
    log_level: str = "INFO"

    @field_validator("slack_webhook_url", "webhook_secret", "llm_base_url", mode="before")
    @classmethod
    def blank_to_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip() or None
        return value

    @field_validator("google_sheets_credentials_json")
    @classmethod
    def check_credentials(cls, value: SecretStr) -> SecretStr:
        try:
            info = json.loads(value.get_secret_value())
        except json.JSONDecodeError:
            raise ValueError("must be the service account key as a JSON string") from None
        required = {"client_email", "private_key", "token_uri"}
        if not isinstance(info, dict) or not required <= info.keys():
            raise ValueError(f"JSON must contain {sorted(required)}")
        return value

    @property
    def google_credentials(self) -> dict[str, Any]:
        return json.loads(self.google_sheets_credentials_json.get_secret_value())


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
