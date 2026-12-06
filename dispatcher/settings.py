"""Parâmetros de Configuração."""

import logging
import sys
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

_LOGGER = logging.getLogger(__name__)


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

    # env_file='.env' carrega as variáveis de ambiente
    # extra='allow' permite carregar tudo o que estiver no Yaml
    model_config = SettingsConfigDict(env_file=".env", extra="allow")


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
