"""Script para cadastrar novos dispositivos no banco SQLite da Bifrost."""

import argparse
import asyncio
import json
from pathlib import Path

from dispatcher.core.device_registry import DeviceRegistry
from dispatcher.core.event_bus import EventBus
from dispatcher.settings import load_configuration
from dispatcher.start import initialize_db
from dispatcher.utils.token import generate_token


async def register(
    device_id: str,
    protocol: str,
    config_json: str,
    config_dir: Path = Path("config"),
    data_dir: Path = Path("data"),
) -> None:
    # Carrega as configurações para pegar o caminho do banco
    settings = load_configuration(config_dir / "config.yaml")
    data_dir.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / settings.registry_db_path

    # Garante que o banco existe e inicializa o Registry
    await initialize_db(db_path)
    registry = DeviceRegistry(db_path=db_path, event_bus=EventBus())

    # Gera um novo token único para o dispositivo
    token = generate_token()

    try:
        config_dict = json.loads(config_json)
    except json.JSONDecodeError:
        print("Erro: O campo 'config' deve ser um JSON válido. Ex: '{\"address\": \"AA:BB:CC\"}'")
        return

    # Salva no SQLite
    await registry.add_device(
        device_id=device_id, protocol=protocol, config=config_dict, token=token
    )

    print("\n" + "=" * 40)
    print(f"✅ Dispositivo '{device_id}' cadastrado com sucesso!")
    print(f"🔑 TOKEN: {token}")
    print("=" * 40)
    print("⚠️ IMPORTANTE: Salve este token. Você precisará dele no código do seu ESP32/ESP8266.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Cadastra dispositivos no SQLite da Bifrost")
    parser.add_argument("id", help="ID único do dispositivo (ex: termohigrometro-01)")
    parser.add_argument("protocol", help="Protocolo (lora, espnow, mqtt)")
    parser.add_argument("config", help='JSON com configs específicas (ex: \'{"address": "MAC"}\')')
    parser.add_argument("-c", "--config-dir", default="config", help="Diretório de configuração")
    parser.add_argument("-d", "--data-dir", default="data", help="Diretório de dados (SQLite)")

    args = parser.parse_args()
    asyncio.run(
        register(
            args.id,
            args.protocol,
            args.config,
            config_dir=Path(args.config_dir),
            data_dir=Path(args.data_dir),
        )
    )
