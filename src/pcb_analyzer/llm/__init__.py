"""OpenAI uyumlu LLM istemcisi ve istemler (SPEC 7)."""
from __future__ import annotations

from ..config import AppConfig, ModelConfig


def make_client(model: ModelConfig, config: AppConfig | None = None, api_key: str | None = None):
    """Ayarlardaki model için istemci. Anahtar verilmezse keyring/ortam/oturum sırasıyla aranır."""
    from .. import keystore
    from .client import LLMClient

    if api_key is None:
        api_key, _ = keystore.get_api_key(model.model_id)
    debug = bool(config and config.thresholds.debug_logging)
    return LLMClient(model, api_key, debug=debug)


def usable_models(config: AppConfig) -> list[ModelConfig]:
    """Etkin ve adresi girilmiş modeller."""
    return [m for m in config.models if m.enabled and m.api_url.strip() and m.model_name.strip()]
