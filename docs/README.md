# Documentação da Dispatcher

Guias para instalar, configurar, desenvolver e operar a **Bifrost Dispatcher**.

## Instalação e Execução

* [Instalação para Desenvolvimento Local](instalando-desenvolvimento.md)
* [Instalação com Docker Container (GHCR e Build Local)](instalando-container.md)
* [Scripts Utilitários](../script/README.md)

## Configuração

Os arquivos reais de configuração são ignorados pelo Git. Use os modelos na pasta `config/` e na raiz do projeto:

* `config/config.yaml.example` → `config/config.yaml` (API, protocolos MQTT/LoRa/ESP-NOW, nomes dos arquivos de log, banco e automações)
* `config/logs.yaml.example` → `config/logs.yaml` (opcional; se ausente, usa configuração padrão colorida em nível `INFO`)
* `config/automations.json.example` → `config/automations.json` (grafo de nós e conexões do Flow Engine)
* `.env.example` → `.env` (override opcional de variáveis de ambiente via `pydantic-settings`)

## Hardware

* [Liberando Portas UART no Raspberry Pi 4](habilitando-uart-raspberry.md)
