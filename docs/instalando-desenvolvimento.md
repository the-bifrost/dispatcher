# Instalação para Desenvolvimento Local

Este guia descreve como preparar o ambiente local para desenvolver, rodar e testar a **Bifrost Dispatcher**.

## Pré-requisitos

* **Python 3.11+**
* `git` (e opcionalmente `uv` ou `pre-commit`)

## 1. Clonar e criar o ambiente virtual

```bash
git clone https://github.com/the-bifrost/dispatcher.git
cd dispatcher
```

Crie e ative o ambiente virtual (com `venv` ou `uv`):

```bash
# Com python -m venv
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

```bash
# Ou com uv
uv venv
source .venv/bin/activate
uv pip install -e ".[dev]"
```

*(Opcional)* Ative o `pre-commit` para rodar `ruff` e checagens básicas a cada commit:

```bash
pre-commit install
```

## 2. Criar os arquivos de configuração

Copie os arquivos `.example` e ajuste conforme seu ambiente (broker MQTT, portas seriais, etc.):

```bash
cp config/config.yaml.example config/config.yaml
cp config/logs.yaml.example config/logs.yaml
cp config/automations.json.example config/automations.json
cp .env.example .env
```

## 3. Executar a Dispatcher

```bash
python -m dispatcher --config config/ --data data/
```

* `--config` (`-c`): diretório com `config.yaml`, `logs.yaml` e `automations.json` (padrão: `config/`).
* `--data` (`-d`): diretório onde o SQLite (`devices.db`) é criado e persistido (padrão: `data/`).

Com a aplicação rodando, a API fica disponível em `http://localhost:8000` (documentação interativa em `http://localhost:8000/docs`).

## 4. Cadastrar dispositivos

Você pode cadastrar dispositivos pela API (`POST /devices`) ou pelo script CLI:

```bash
python script/register_device.py sensor_cozinha espnow '{"address": "AA:BB:CC:DD:EE:FF"}'
```

## 5. Verificações de qualidade e testes

Os mesmos comandos executados no CI:

```bash
ruff check .
ruff format --check .
mypy --strict dispatcher
pytest -v
```
