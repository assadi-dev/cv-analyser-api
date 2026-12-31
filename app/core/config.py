"""
Application configuration module.

Loads all settings from environment variables with strict typing and validation.
"""

from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.identity import APP_NAME, APP_VERSION


class Settings(BaseSettings):
    """Central application settings — loaded from .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # -------------------------------------------------------------------------
    # Application
    # -------------------------------------------------------------------------
    debug: bool = Field(default=False, description="Enable debug mode")
    environment: Literal["development", "staging", "production"] = Field(
        default="development",
        description="Deployment environment",
    )

    @property
    def app_name(self) -> str:
        """Not a setting: it comes with the code, like the version."""
        return APP_NAME

    @property
    def app_version(self) -> str:
        return APP_VERSION

    # -------------------------------------------------------------------------
    # Database
    # -------------------------------------------------------------------------
    database_url: str = Field(
        ...,
        description="Async PostgreSQL connection string (asyncpg driver)",
    )
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=20, ge=0, le=100)

    # -------------------------------------------------------------------------
    # Security — FastAPI autonomous JWT
    # -------------------------------------------------------------------------
    secret_key: str = Field(
        ...,
        min_length=32,
        description="HMAC secret key for signing API tokens",
    )
    algorithm: str = Field(default="HS256")
    access_token_expire_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_expire_days: int = Field(default=30, ge=1, le=365)

    # The app whose Google sign-ins are accepted. Several (web, Android, iOS) are
    # separated by commas. Empty: Google is off.
    google_client_id: str = Field(default="")

    # Shared with the Next.js server, which signs visitors in on their behalf: proves
    # that the visitor address it gives can be believed. Empty: that address is ignored.
    web_server_key: str = Field(default="", pattern=r"^$|^.{32,}$")

    # -------------------------------------------------------------------------
    # CORS
    # -------------------------------------------------------------------------
    allowed_origins: list[str] = Field(
        default=["http://localhost:3000"],
        description="List of allowed CORS origins",
    )

    # -------------------------------------------------------------------------
    # Logging
    # -------------------------------------------------------------------------
    log_dir: str = Field(default="logs", description="Directory for JSON log files")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(
        default="INFO"
    )

    # -------------------------------------------------------------------------
    # E-mails
    # -------------------------------------------------------------------------
    # Where the links of the e-mails lead.
    web_app_url: str = Field(default="http://localhost:3000", pattern=r"^https?://[^/]+$")
    # Empty: nothing is sent. In development the e-mails are written to MAIL_DIR.
    smtp_host: str = Field(default="")
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = Field(default="")
    smtp_password: SecretStr = Field(default=SecretStr(""))
    # starttls: port 587. tls: port 465. none: a local test server only.
    smtp_security: Literal["starttls", "tls", "none"] = Field(default="starttls")
    # The address alone: the name shown beside it is the product's.
    mail_from: str = Field(default="")
    mail_dir: str = Field(default="mails")

    # -------------------------------------------------------------------------
    # AI Provider
    # -------------------------------------------------------------------------
    default_ai_base_url: str = Field(default="http://localhost:11434")
    llm_temperature: float = Field(default=0.3)

    # -------------------------------------------------------------------------
    # Chat compaction — keeps a long thread inside the model's context window
    # -------------------------------------------------------------------------
    chat_compaction_enabled: bool = Field(default=True)
    # The size the prompt of one chat turn should stay under. Deliberately NOT
    # the model's maximum window: Ollama models often run with a far smaller
    # num_ctx than they advertise, and quality drops well before the limit.
    # Lower it for a small local model, raise it for a 128k+ hosted one.
    chat_context_budget_tokens: int = Field(default=16_000, ge=1_000)
    # Compaction starts once a turn's prompt reaches this share of the budget,
    # which leaves room for the turns that happen while it is running.
    chat_compaction_trigger_ratio: float = Field(default=0.7, gt=0, le=1)
    # Most recent messages always sent word for word, never summarized.
    chat_compaction_keep_messages: int = Field(default=6, ge=2)
    # Most a single compaction run reads: bounds its cost, long threads are
    # caught up over several runs.
    chat_compaction_input_max_tokens: int = Field(default=6_000, ge=500)
    # Room kept in the budget for the answer itself.
    chat_reply_reserve_tokens: int = Field(default=1_500, ge=0)

    # -------------------------------------------------------------------------
    # Following the AI calls (Langfuse) — off without the two keys
    # -------------------------------------------------------------------------
    langfuse_public_key: str = Field(default="")
    langfuse_secret_key: SecretStr = Field(default=SecretStr(""))
    # The European region of Langfuse Cloud.
    langfuse_base_url: str = Field(default="https://cloud.langfuse.com", pattern=r"^https?://[^/]+$")
    # Sends the CV, the offer and the answers too: for made-up CVs, in development.
    langfuse_capture_content: bool = Field(default=False)

    # -------------------------------------------------------------------------
    # File storage
    # -------------------------------------------------------------------------
    upload_dir: str = Field(default="uploads")
    # The application announces this same limit (MAX_CV_SIZE_MB in src/lib/cv-file.ts).
    max_cv_size_mb: int = Field(default=5, ge=1, le=50)
    cv_dir: str = Field(default="cv")
    # An S3-compatible bucket (RustFS, AWS...). Empty: the files stay in UPLOAD_DIR.
    s3_bucket: str = Field(default="")
    # Address of the server. Empty: Amazon S3.
    s3_endpoint: str = Field(default="", pattern=r"^(https?://[^/]+/?)?$")
    s3_region: str = Field(default="us-east-1")
    s3_access_key: str = Field(default="")
    s3_secret_key: SecretStr = Field(default=SecretStr(""))

    # -------------------------------------------------------------------------
    # Allowed CV extensions
    # -------------------------------------------------------------------------
    allowed_cv_extensions: list[str] = Field(default=[".pdf", ".docx", ".txt"])

    # -------------------------------------------------------------------------
    # OCR
    # -------------------------------------------------------------------------
    ocr_dpi: int = Field(default=300)
    # Tesseract language codes joined with "+". French first, English kept for
    # the technical terms French CVs are full of. Each code needs its traineddata
    # installed (apt: tesseract-ocr-fra; brew: tesseract-lang).
    ocr_languages: str = Field(default="fra+eng")
    ocr_image_bytes_format: str = Field(default="png")

    # -------------------------------------------------------------------------
    # Computed properties
    # -------------------------------------------------------------------------
    @property
    def max_cv_size_bytes(self) -> int:
        """Maximum CV file size in bytes."""
        return self.max_cv_size_mb * 1024 * 1024

    @property
    def google_client_ids(self) -> list[str]:
        return [value.strip() for value in self.google_client_id.split(",") if value.strip()]

    @property
    def is_production(self) -> bool:
        """True when running in production environment."""
        return self.environment == "production"

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, v: str) -> str:
        """Ensure async driver is used."""
        if not v.startswith("postgresql+asyncpg://"):
            raise ValueError(
                "DATABASE_URL must use asyncpg driver: "
                "postgresql+asyncpg://user:pass@host:port/db"
            )
        return v

    @model_validator(mode="after")
    def validate_emails(self) -> Self:
        """A half-filled setup is refused at startup, not at the first e-mail."""
        if self.smtp_host and not self.mail_from:
            raise ValueError("MAIL_FROM is required with SMTP_HOST")
        if self.smtp_username and self.smtp_security == "none":
            raise ValueError("SMTP_SECURITY=none would send the SMTP password in clear")
        if self.environment != "development" and not self.web_app_url.startswith("https://"):
            raise ValueError("WEB_APP_URL must be the https address of the web app")
        return self

    @model_validator(mode="after")
    def validate_storage(self) -> Self:
        """A half-filled setup would quietly keep the files on disk."""
        filled = [self.s3_bucket, self.s3_access_key, self.s3_secret_key.get_secret_value()]
        if any(filled) and not all(filled):
            raise ValueError("S3_BUCKET, S3_ACCESS_KEY and S3_SECRET_KEY go together")
        return self

    @model_validator(mode="after")
    def validate_tracing(self) -> Self:
        if bool(self.langfuse_public_key) != bool(self.langfuse_secret_key.get_secret_value()):
            raise ValueError("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY go together")
        if self.langfuse_capture_content and self.environment != "development":
            raise ValueError("LANGFUSE_CAPTURE_CONTENT is for development only: it sends the CVs")
        return self


# Singleton — import this everywhere
settings = Settings()  # type: ignore[call-arg]



