# Agent Guidelines — Bifrost Dispatcher

Diretrizes de engenharia e qualidade de código Python para a **Bifrost Dispatcher**. Todas as contribuições (humanas ou via agentes de IA) devem seguir este documento.

## Contexto do Projeto

* **Arquitetura:** núcleo IoT assíncrono orientado a eventos (`asyncio`) sobre `EventBus` (`dispatcher/core/event_bus.py`), com `OnboardingManager`, `DeviceRegistry`, `StateMachine`, `History` (SQLite via `aiosqlite`), `FlowRunner` (`dispatcher/engine/`) e `BifrostAPI` (`FastAPI` + WebSocket).
* **Injeção de dependências:** evite singletons globais; `EventBus`, `OnboardingManager`, `DeviceRegistry`, `StateMachine`, `History` e `FlowRunner` devem ser injetados explicitamente.
* **Protocolos plugáveis:** novos protocolos vivem em `dispatcher/protocols/` e expõem `async def setup_protocol(config_dir: Path, raw_config: dict[str, Any], event_bus: EventBus)`. Entradas publicam `ProtocolMessageEvent` (`{envelope, protocol, meta}`) em `protocol.message_received`; saídas seriais resolvem apenas o endereço físico escalar (`device.config["address"]`) em `dst` e serializam com `exclude={"token"}, exclude_none=True`.

## Princípios Gerais

* Priorize clareza, simplicidade e manutenibilidade em vez de soluções excessivamente engenhosas.
* Escreva apenas o código necessário para resolver o problema (DRY, sem código morto ou abstrações especulativas).
* Reutilize bibliotecas padrão ou já presentes em `pyproject.toml` antes de introduzir novas dependências.
* Prefira `asyncio` não-bloqueante em todo o caminho de execução (I/O de banco, rede e serial).

## Ferramentas Padrão

* **Gerenciamento de ambiente e pacotes:** `uv` (`uv venv`, `uv pip install -e ".[dev]"`).
* **Lint e formatação:** `ruff` (`ruff check .` e `ruff format --check .`), substituindo Black, isort e flake8.
* **Tipagem estática:** `mypy --strict dispatcher`.
* **Testes:** `pytest` + `pytest-asyncio` (`pytest -v`).
* **Logs:** use `logging.getLogger(__name__)` (`_LOGGER.info`, `_LOGGER.warning`, `_LOGGER.error`, `_LOGGER.exception`) em vez de `print` no código do pacote `dispatcher/`.

## Estilo e Formatação

* Siga PEP 8 com indentação de 4 espaços e limite de **100 caracteres por linha** (conforme `pyproject.toml`).
* Nomenclatura: `snake_case` para funções/variáveis, `PascalCase` para classes, `UPPER_CASE` para constantes.
* Não use emojis nem símbolos unicode decorativos no código-fonte de `dispatcher/` (exceto em testes específicos de encoding ou scripts CLI interativos quando apropriado).
* Evite comentários redundantes que apenas repetem o que o código já deixa óbvio; comente o *porquê*, não o *o quê*.
* Nunca inclua comentários que mencionem este arquivo de diretrizes ou o prompt do usuário.

## Documentação e Docstrings

* Inclua docstrings em funções, classes e métodos públicos.
* Documente parâmetros, retornos e exceções quando não forem triviais pela assinatura.
* Mantenha `README.md`, `docs/` e `config/*.example` sincronizados quando alterar comportamento, CLI ou configurações.

## Tipagem (`mypy --strict`)

* Todas as assinaturas de funções e métodos devem ter type hints completos (parâmetros e retorno).
* Use sintaxe Python 3.11+ (`T | None`, `list[str]`, `dict[str, Any]` — nunca `Optional[T]` ou `List`/`Dict` do `typing`).
* Evite `Any` sempre que um tipo concreto ou `Protocol`/`TypedDict`/modelo `BaseModel` for aplicável.
* Todo código em `dispatcher/` deve passar sem erros em `mypy --strict dispatcher`.

## Tratamento de Erros e Recursos

* Nunca use `except:` genérico (bare except) nem engula exceções silenciosamente sem logar.
* Capture exceções específicas sempre que possível e forneça mensagens de log com contexto útil.
* Use context managers (`with` / `async with`) para conexões SQLite, arquivos e recursos externos.
* Em chamadas de `logging`, prefira formatação lazy (`_LOGGER.info("Dispositivo: %s", device_id)`).

## Design de Funções e Classes

* Mantenha funções e classes focadas em uma única responsabilidade (SRP).
* Nunca use objetos mutáveis (`list`, `dict`, `set`) como valores padrão de argumentos.
* Use retorno antecipado (*early return*) para reduzir aninhamento.
* Mantenha `__init__` simples; evite I/O dentro de construtores (use métodos `async` como `start()`/`restore()`).
* Prefira composição a herança e use modelos `pydantic.BaseModel` ou `dataclasses` para estruturas de dados.
* Use `is` / `is not` para comparar com `None`, `True` e `False`.

## Testes (`pytest`)

* Escreva testes unitários/de integração para novas funcionalidades e correções de bugs em `tests/`.
* Siga o padrão **Arrange–Act–Assert**.
* Use `tmp_path` para bancos SQLite e arquivos temporários (`automations.json`, configs) e faça mock de dependências externas (portas seriais, brokers MQTT).
* Não commite testes comentados ou pulados sem justificativa clara.

## Imports e Dependências

* Evite imports curinga (`from module import *`).
* Declare novas dependências em `pyproject.toml` (e `[project.optional-dependencies].dev` para ferramentas de desenvolvimento).
* Deixe a ordenação de imports sob responsabilidade do Ruff (`select = [..., "I", ...]`).

## Segurança

* Nunca armazene senhas, tokens, chaves de API ou credenciais reais no código ou nos arquivos versionados — use `.env` e `config/*.yaml` (ambos no `.gitignore`).
* Nunca exponha ou logue tokens, hashes ou senhas (ex.: `GET /devices` deve sempre omitir o campo `token`).

## Controle de Versão (Conventional Commits)

* O versionamento (`v2.0.0-beta.x`) e o `CHANGELOG.md` são automatizados via **Release Please** na `main`.
* Use **Conventional Commits** (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `ci:`, `chore:`) com mensagens claras e objetivas.
* Nunca commite código comentado, `print` de debug, breakpoints ou arquivos locais de runtime (`data/`, `logs/`, `config/config.yaml`, `.env`).

## Checklist Antes de Commitar

- [ ] `ruff check .` passa sem erros
- [ ] `ruff format --check .` passa sem alterações pendentes
- [ ] `mypy --strict dispatcher` passa sem erros
- [ ] `pytest -v` passa com todos os testes verdes
- [ ] Funções/classes públicas documentadas e tipadas
- [ ] Sem código comentado, debug statements ou credenciais
