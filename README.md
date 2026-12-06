# Bifrost Dispatcher

A **Dispatcher** é o núcleo central orientado a eventos da **Bifrost**, responsável por unificar múltiplos protocolos IoT (**MQTT**, **ESP-NOW** e **LoRa**), autenticar dispositivos, manter estado e histórico em SQLite, executar automações em grafo (*Flow Engine*) e expor uma API REST + WebSocket.

## Arquitetura (V2 — Event-Driven)

```text
Protocolos (MQTT / ESP-NOW / LoRa) ou POST /messages
        │  protocol.message_received ({envelope, protocol, meta})
        ▼
    EventBus (pub/sub assíncrono)
        │
        ▼
  DeviceRegistry + OnboardingManager (SQLite + token SHA-256)
        ├── device.discovered    (hello com pairing ativo -> fila de pendentes)
        ├── device.unregistered  (dispositivo não cadastrado fora de pairing)
        ├── device.auth_failed   (missing_token / invalid_token)
        └── device.message_validated (envelope sanitizado, token=None)
                ├── StateMachine (estado atual persistido -> device.state_changed)
                ├── History (gravação em lote no SQLite -> GET /history)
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

* **Protocolos plugáveis (`dispatcher/protocols/`):** descoberta dinâmica via `config.yaml` para `mqtt` (`topic_in` configurável, reconexão automática com backoff exponencial e `retain=False`), `espnow` e `lora` (seriais assíncronos com reconexão automática em backoff exponencial, `dst` físico escalar via `device.config["address"]` e serialização sem `token`).
* **Registro, onboarding híbrido e autenticação (`DeviceRegistry` + `OnboardingManager`):** persistência em SQLite (`data/devices.db`) com hash `SHA-256` (`sha256:` + `hmac.compare_digest`), pré-provisionamento manual (`POST /devices` exibe o token 1x) e auto-discovery passivo com modo pairing (TTL + provisão via `type="provision"`). O `token` é removido do `Envelope` após validação e nunca vaza na saída, logs ou WebSocket.
* **Máquina de estados (`StateMachine`):** mantém em memória e persiste em `device_states` o último estado conhecido de cada dispositivo, com restauração automática na inicialização.
* **Histórico em lote (`History`):** grava eventos validados na tabela `history` em lotes assíncronos com drenagem garantida no shutdown gracioso (`SIGINT`/`SIGTERM`).
* **Motor de automações (`FlowRunner`):** suporta múltiplos flows nomeados (`flows: [{id, name, enabled, nodes, wires}]`, com retrocompatibilidade para `{nodes, wires}`), validação de schema e detecção de ciclos (DFS) no `POST /automations`, e nós `input`, `filter`, `switch`, `throttle`, `debounce`, `transform` (com expressões AST seguras), `timer`, `debug` (emitindo em `WS /events`) e `output`, com recarregamento em quente.
* **API REST + WebSocket (`BifrostAPI`):** autenticação configurável por API Key (`X-API-Key`, `Authorization: Bearer` e `?api_key=` no WS; `GET /` aberto como healthcheck) e CORS configurável via `config.yaml` ou `.env`:
  * `GET /` — status da Dispatcher
  * `GET /devices`, `POST /devices`, `PUT /devices/{device_id}` e `DELETE /devices/{device_id}` — CRUD de dispositivos (token exibido apenas 1x no `POST`, omitido nos demais)
  * `GET /onboarding/pairing` e `POST /onboarding/pairing` — consulta e ativação/desativação do modo pairing com TTL
  * `GET /onboarding/pending`, `POST /onboarding/pending/{device_id}/approve` e `DELETE /onboarding/pending/{device_id}` — gestão e aprovação de dispositivos descobertos
  * `GET /states` e `GET /states/{device_id}` — consulta do último estado conhecido
  * `GET /history` — consulta paginada/filtrada do histórico (`device_id`, `limit`)
  * `GET /automations` e `POST /automations` — leitura e atualização em quente do flow
  * `POST /messages` — injeção manual de envelopes no `EventBus`
  * `WS /events` — streaming em tempo real de `message`, `state_changed`, `device_discovered`, `device_unregistered`, `auth_failed` e `debug`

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
* **Versionamento:** automatizado com **Release Please** na `main` usando Conventional Commits.
* **Containers:** build multi-arquitetura (`linux/amd64` e `linux/arm64`) publicado automaticamente no **GHCR** (`ghcr.io/the-bifrost/dispatcher`).

## Documentação

* [Índice da Documentação](docs/README.md)
* [Instalação para Desenvolvimento Local](docs/instalando-desenvolvimento.md)
* [Instalação com Docker Container](docs/instalando-container.md)
* [Habilitando Portas UART no Raspberry Pi 4](docs/habilitando-uart-raspberry.md)
* [Scripts Utilitários](script/README.md)
