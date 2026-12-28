from typing import Literal

# Services that work without a key.
KEYLESS_PROVIDERS = ("ollama", "custom")

MissingAISetting = Literal["service_missing", "model_missing", "key_missing"]


def missing_ai_setting(
    provider: str | None, model: str | None, has_key: bool
) -> MissingAISetting | None:
    """What keeps an AI service from being used, None when nothing does."""
    if not provider:
        return "service_missing"
    if not model:
        return "model_missing"
    if not has_key and provider not in KEYLESS_PROVIDERS:
        return "key_missing"
    return None


class PreferencesDefaultConfigs:
    """No AI service here: it stays empty until the user chooses one."""

    preferred_language: str = "fr"
    ats_threshold: int = 70
    recommendation_detail: str = "detailed"
