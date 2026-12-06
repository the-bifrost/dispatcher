"""Parâmetros de Configuração."""

import json
import logging
import sys
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

_LOGGER = logging.getLogger(__name__)


def _parse_cors_origins(raw: Any) -> list[str]:
    """Normaliza origens CORS a partir de lista, JSON string ou CSV."""
    if raw is None:
        return ["*"]

    if isinstance(raw, list):
        cleaned = [str(item).strip() for item in raw if str(item).strip()]
        return cleaned or ["*"]

    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return ["*"]
        if text.startswith("["):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, list):
                    cleaned = [str(item).strip() for item in parsed if str(item).strip()]
                    return cleaned or ["*"]
            except json.JSONDecodeError:
                _LOGGER.warning("CORS_ORIGINS JSON inválido; tentando formato CSV.")
        cleaned = [part.strip() for part in text.split(",") if part.strip()]
        return cleaned or ["*"]

    return ["*"]


class Settings(BaseSettings):
    """Carrega informações de um arquivo .env, caso não existir, salva como um valor padrão."""

    # Configurações de logs
    logger_config_path: str = "logs.yaml"

    # Configurações do registry
    registry_db_path: str = "devices.db"

    # Configurações do Flow Engine
    automations_path: str = "automations.json"

    # Configurações da API
    api: dict[str, Any] = Field(default_factory=lambda: {"host": "0.0.0.0", "port": 8000})
    api_key: str | None = None
    cors_origins: Annotated[list[str] | str | None, NoDecode] = None

    # env_file='.env' carrega as variáveis de ambiente
    # extra='allow' permite carregar tudo o que estiver no Yaml
    model_config = SettingsConfigDict(env_file=".env", extra="allow")

    def get_api_key(self) -> str | None:
        """Retorna a API Key configurada (priorizando api.api_key sobre API_KEY)."""
        api_cfg_key = self.api.get("api_key")
        if isinstance(api_cfg_key, str) and api_cfg_key.strip():
            return api_cfg_key.strip()
        if isinstance(self.api_key, str) and self.api_key.strip():
            return self.api_key.strip()
        return None

    def get_cors_origins(self) -> list[str]:
        """Retorna a lista de origens CORS configuradas (priorizando api.cors_origins)."""
        if "cors_origins" in self.api and self.api["cors_origins"] is not None:
            return _parse_cors_origins(self.api["cors_origins"])
        return _parse_cors_origins(self.cors_origins)


def load_config_file(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Configuração não encontrada em: {path}")

    content = path.read_text(encoding="utf-8")
    loaded = yaml.safe_load(content)
    return loaded if isinstance(loaded, dict) else {}


def load_configuration(path: Path) -> Settings:
    try:
        config_file_data = load_config_file(path)
        return Settings(**config_file_data)
    except ValidationError as e:
        # Caso tenha algum erro, mata o programa, para evitar configurações incorretas
        _LOGGER.fatal("Erro de configuração - %s", e)
        sys.exit(1)
