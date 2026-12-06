# Bifrost Dispatcher

A **Dispatcher** é o núcleo central orientado a eventos da **Bifrost**, responsável por unificar múltiplos protocolos IoT (**MQTT**, **ESP-NOW** e **LoRa**), autenticar dispositivos, manter estado e histórico em SQLite, executar automações em grafo (*Flow Engine*) e expor uma API REST + WebSocket.

## Arquitetura (V2 — Event-Driven)

```text
Protocolos (MQTT / ESP-NOW / LoRa)
        │  protocol.message_received
        ▼
    EventBus (pub/sub assíncrono)
        │
        ▼
  DeviceRegistry (SQLite + token bcrypt)
        ├── device.unknown
        └── device.message_validated
                ├── StateMachine (estado atual persistido -> device.state_changed)
                ├── History (gravação em lote no SQLite)
                ├── FlowRunner (nós: input -> filter -> transform -> debug -> output)
                │       └── protocol.send_to.<protocolo>
                └── BifrostAPI (FastAPI REST + WebSocket /events)
```

## Envelope padrão

Todas as mensagens trafegam em um envelope JSON validado com Pydantic:

```json
{
  "v": 1,
  "src": "sensor_cozinha",
  "token": "seu-token-hexadecimal",
  "dst": null,
  "type": "telemetry",
  "ts": 1700000000.0,
  "payload": {
    "temperature": 26.5
  }
}
```

## Funcionalidades

* **Protocolos plugáveis (`dispatcher/protocols/`):** descoberta dinâmica via `config.yaml` para `mqtt`, `espnow` e `lora` (seriais assíncronos).
* **Registro e autenticação (`DeviceRegistry`):** persistência em SQLite (`data/devices.db`) com hash `bcrypt` para tokens de dispositivos.
* **Máquina de estados (`StateMachine`):** mantém em memória e persiste em `device_states` o último estado conhecido de cada dispositivo, com restauração automática na inicialização.
* **Histórico em lote (`History`):** grava eventos validados na tabela `history` em lotes assíncronos.
* **Motor de automações (`FlowRunner`):** pipeline de nós (`input`, `filter`, `transform`, `debug`, `output`) definido em `config/automations.json`, com recarregamento em quente via API.
* **API REST + WebSocket (`BifrostAPI`):**
  * `GET /` — status da Dispatcher
  * `GET /devices` e `POST /devices` — listagem (sem expor token) e cadastro de dispositivos
  * `GET /states` e `GET /states/{device_id}` — consulta do último estado conhecido
  * `GET /automations` e `POST /automations` — leitura e atualização em quente do flow
  * `POST /messages` — injeção manual de envelopes no `EventBus`
  * `WS /events` — streaming em tempo real de `message`, `unknown` e `state_changed`

## Início rápido

### Executando localmente (Python 3.11+)

```bash
cp config/config.yaml.example config/config.yaml
cp config/logs.yaml.example config/logs.yaml
cp config/automations.json.example config/automations.json

python -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

python -m dispatcher --config config/ --data data/
```

### Executando com Docker / GHCR

```bash
cp docker-compose.example docker-compose.yml
docker compose up -d
```

## Qualidade, testes e CI/CD

```bash
ruff check .
ruff format --check .
mypy --strict dispatcher
pytest -v
```

* **CI:** valida `ruff`, `mypy --strict` e `pytest` em pushes na `main` e Pull Requests.
* **Versionamento:** automatizado com **Release Please** (atualmente em canal pré-release `v2.0.0-beta.x`) usando Conventional Commits.
* **Containers:** build multi-arquitetura (`linux/amd64` e `linux/arm64`) publicado automaticamente no **GHCR** (`ghcr.io/the-bifrost/dispatcher`).

## Documentação

* [Índice da Documentação](docs/README.md)
* [Instalação para Desenvolvimento Local](docs/instalando-desenvolvimento.md)
* [Instalação com Docker Container](docs/instalando-container.md)
* [Habilitando Portas UART no Raspberry Pi 4](docs/habilitando-uart-raspberry.md)
* [Scripts Utilitários](script/README.md)
