# Instalação com Docker Container

A **Bifrost Dispatcher** publica imagens multi-arquitetura (`linux/amd64` e `linux/arm64`, compatível com Raspberry Pi) no **GitHub Container Registry (GHCR)**:

* Pré-release (beta atual): `ghcr.io/the-bifrost/dispatcher:beta` (ou versão fixa como `:2.0.0-beta.1`)
* Estável (a partir da `v2.0.0`): `ghcr.io/the-bifrost/dispatcher:latest`

## Pré-requisitos

* Docker e Docker Compose instalados (veja [script/install-docker.sh](../script/install-docker.sh) se estiver em um Raspberry Pi / Debian).
* Arquivos de configuração criados em `config/` a partir dos `.example`:

```bash
cp config/config.yaml.example config/config.yaml
cp config/logs.yaml.example config/logs.yaml
cp config/automations.json.example config/automations.json
```

## 1. Rodando em produção (imagem do GHCR)

Copie o exemplo de compose:

```bash
cp docker-compose.example docker-compose.yml
```

Suba o container:

```bash
docker compose pull
docker compose up -d
```

Os dados persistentes (SQLite `devices.db`) ficam salvos no volume `bifrost-data` montado em `/app/data`, enquanto `./config` é montado em `/app/config` como somente leitura (remova `:ro` se quiser editar `automations.json` via `POST /automations`).

Para atualizar para uma nova versão:

```bash
docker compose pull
docker compose up -d
```

## 2. Desenvolvendo com build local

Para buildar a imagem localmente e montar o código-fonte `./dispatcher` no container:

```bash
cp docker-compose.override.example docker-compose.override.yml
docker compose up -d --build
```

* Após alterações em código Python ou configurações: `docker compose restart`
* Após alterações em dependências (`pyproject.toml`) ou pacotes de sistema (`Dockerfile`): `docker compose up -d --build`
