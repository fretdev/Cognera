"""
Centralized app configuration, loaded from environment variables.
Import `settings` anywhere you need a config value instead of reading
os.environ directly — keeps every secret/setting defined in one place.
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    supabase_url: str
    supabase_service_role_key: str

    gemini_api_key: str
    gemini_api_keys: str = ""
    gemini_chat_model: str = "gemini-2.0-flash-lite"
    gemini_embedding_model: str = "gemini-embedding-001"

    openrouter_api_key: str = ""
    openrouter_api_keys: str = ""
    groq_api_key: str = ""
    groq_api_keys: str = ""
    preferred_chat_provider: str = "auto"

    cors_origins: str = "http://localhost:3000"
    admin_emails: str = ""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    @property
    def cors_origin_list(self) -> list[str]:
        return [
            origin.strip().strip('"').strip("'").rstrip("/")
            for origin in self.cors_origins.split(",")
            if origin.strip()
        ]

    @property
    def admin_email_set(self) -> set[str]:
        return {
            email.strip().strip('"').strip("'").lower()
            for email in self.admin_emails.split(",")
            if email.strip()
        }


settings = Settings()
