from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=False)

    app_timezone: str = Field(default="UTC", alias="APP_TIMEZONE")
    deadline_local_time: str = Field(default="20:00", alias="DEADLINE_LOCAL_TIME")
    scheduler_poll_seconds: int = Field(default=15, alias="SCHEDULER_POLL_SECONDS")

    database_path: str = Field(default="./data/gymorpay.db", alias="DATABASE_PATH")
    evidence_dir: str = Field(default="./data/evidence", alias="EVIDENCE_DIR")
    checkin_max_file_mb: int = Field(default=12, alias="CHECKIN_MAX_FILE_MB")
    checkin_token: str = Field(default="change-this", alias="CHECKIN_TOKEN")

    vlm_api_base_url: str = Field(default="https://api.openai.com/v1", alias="VLM_API_BASE_URL")
    vlm_api_key: Optional[str] = Field(default=None, alias="VLM_API_KEY")
    vlm_model: str = Field(default="gpt-4.1-mini", alias="VLM_MODEL")
    vlm_timeout_seconds: int = Field(default=40, alias="VLM_TIMEOUT_SECONDS")
    vlm_disabled: bool = Field(default=False, alias="VLM_DISABLED")

    bunq_enabled: bool = Field(default=False, alias="BUNQ_ENABLED")
    bunq_api_base_url: str = Field(default="https://api.bunq.com/v1", alias="BUNQ_API_BASE_URL")
    bunq_api_key: Optional[str] = Field(default=None, alias="BUNQ_API_KEY")
    bunq_private_key_path: Optional[str] = Field(default=None, alias="BUNQ_PRIVATE_KEY_PATH")
    bunq_public_key_path: Optional[str] = Field(default=None, alias="BUNQ_PUBLIC_KEY_PATH")
    bunq_device_description: str = Field(default="GymOrPay Local Executor", alias="BUNQ_DEVICE_DESCRIPTION")
    bunq_permitted_ip: Optional[str] = Field(default=None, alias="BUNQ_PERMITTED_IP")
    bunq_user_id: Optional[int] = Field(default=None, alias="BUNQ_USER_ID")
    bunq_monetary_account_id: Optional[int] = Field(default=None, alias="BUNQ_MONETARY_ACCOUNT_ID")

    penalty_amount_eur: str = Field(default="75.00", alias="PENALTY_AMOUNT_EUR")
    penalty_counterparty_iban: Optional[str] = Field(default=None, alias="PENALTY_COUNTERPARTY_IBAN")
    penalty_counterparty_name: Optional[str] = Field(default=None, alias="PENALTY_COUNTERPARTY_NAME")
    penalty_description_prefix: str = Field(default="GymOrPay penalty", alias="PENALTY_DESCRIPTION_PREFIX")

    request_timeout_seconds: int = Field(default=25, alias="REQUEST_TIMEOUT_SECONDS")

    mobile_pairing_token: str = Field(default="replace-mobile-pairing-token", alias="MOBILE_PAIRING_TOKEN")
    mobile_challenge_ttl_seconds: int = Field(default=60, alias="MOBILE_CHALLENGE_TTL_SECONDS")
    mobile_max_timestamp_drift_seconds: int = Field(default=90, alias="MOBILE_MAX_TIMESTAMP_DRIFT_SECONDS")
    mobile_challenge_rate_limit_count: int = Field(default=12, alias="MOBILE_CHALLENGE_RATE_LIMIT_COUNT")
    mobile_challenge_rate_limit_window_seconds: int = Field(default=60, alias="MOBILE_CHALLENGE_RATE_LIMIT_WINDOW_SECONDS")
    mobile_submit_rate_limit_count: int = Field(default=20, alias="MOBILE_SUBMIT_RATE_LIMIT_COUNT")
    mobile_submit_rate_limit_window_seconds: int = Field(default=60, alias="MOBILE_SUBMIT_RATE_LIMIT_WINDOW_SECONDS")

    require_https: bool = Field(default=True, alias="REQUIRE_HTTPS")
    single_process_enforce: bool = Field(default=True, alias="SINGLE_PROCESS_ENFORCE")
    process_lock_path: str = Field(default="./data/gymorpay.lock", alias="PROCESS_LOCK_PATH")

    @property
    def root_dir(self) -> Path:
        return Path(__file__).resolve().parent.parent

    @property
    def database_file(self) -> Path:
        p = Path(self.database_path)
        return p if p.is_absolute() else self.root_dir / p

    @property
    def evidence_path(self) -> Path:
        p = Path(self.evidence_dir)
        return p if p.is_absolute() else self.root_dir / p

    @property
    def bunq_private_key_file(self) -> Optional[Path]:
        if not self.bunq_private_key_path:
            return None
        p = Path(self.bunq_private_key_path)
        return p if p.is_absolute() else self.root_dir / p

    @property
    def bunq_public_key_file(self) -> Optional[Path]:
        if not self.bunq_public_key_path:
            return None
        p = Path(self.bunq_public_key_path)
        return p if p.is_absolute() else self.root_dir / p

    @property
    def process_lock_file(self) -> Path:
        p = Path(self.process_lock_path)
        return p if p.is_absolute() else self.root_dir / p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
