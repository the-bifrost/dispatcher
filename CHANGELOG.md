# Changelog

## [2.0.0](https://github.com/the-bifrost/dispatcher/compare/v2.0.0-beta.3...v2.0.0) (2026-12-06)


### Features

* segurança da API, Flow Engine v2, reconexão serial e graduação para v2.0.0 GA ([2d86c12](https://github.com/the-bifrost/dispatcher/commit/2d86c1209cbff128edad7dc94218abd5da393a57))


### Miscellaneous Chores

* graduate Bifrost Dispatcher to stable v2.0.0 ([3d6d783](https://github.com/the-bifrost/dispatcher/commit/3d6d783245daccd870e57056743ff006cbe31393))

## [2.0.0-beta.3](https://github.com/the-bifrost/dispatcher/compare/v2.0.0-beta.2...v2.0.0-beta.3) (2026-12-06)


### ⚠ BREAKING CHANGES

* **protocols:** use scalar physical dst on serial and sanitize outbound frames
* sanitize envelope, migrate tokens to sha256 and structure protocol events

### Features

* **core:** add graceful shutdown, history endpoint and device CRUD ([f462b13](https://github.com/the-bifrost/dispatcher/commit/f462b130af6490aafde3bda840cecfd01c1b6bd2))
* **mqtt:** add configurable topic_in and auto-reconnect with backoff ([76b51cd](https://github.com/the-bifrost/dispatcher/commit/76b51cd54d8db51243616d582d8a1931de44a6b8))
* **onboarding:** add hybrid onboarding, pairing mode and sanitized WS events ([46b0912](https://github.com/the-bifrost/dispatcher/commit/46b091269fbc5b6754c8253430e2179a51cf80a8))
* **protocols:** use scalar physical dst on serial and sanitize outbound frames ([0dd9540](https://github.com/the-bifrost/dispatcher/commit/0dd95404cb7b38b9e3a7dd964ce134742d7fa1c7))
* sanitize envelope, migrate tokens to sha256 and structure protocol events ([6576fa2](https://github.com/the-bifrost/dispatcher/commit/6576fa253d14e621924bb1f596c62af4bbd3cc80))

## [2.0.0-beta.2](https://github.com/the-bifrost/dispatcher/compare/v2.0.0-beta.1...v2.0.0-beta.2) (2026-12-06)


### Documentation

* adiciona GEMINI.md adaptado à Bifrost Dispatcher ([e3b0de2](https://github.com/the-bifrost/dispatcher/commit/e3b0de223d0e039e18ea7bcb14417293ff5b6b70))
* atualiza documentação da V2 e limpa .gitignore ([17aab21](https://github.com/the-bifrost/dispatcher/commit/17aab216c1988983f619fb0bfec0b32f9c46ad9b))

## [2.0.0-beta.1](https://github.com/the-bifrost/dispatcher/compare/v2.0.0-beta.0...v2.0.0-beta.1) (2026-12-06)


### Features

* add action para publicar container no ghrc ao dar pull em tags ([1cfbbd9](https://github.com/the-bifrost/dispatcher/commit/1cfbbd908210501c03f0c1334a9e81d89fe66606))
* add ci para verificações antes de dar push ([b4722c6](https://github.com/the-bifrost/dispatcher/commit/b4722c6512550e1df2718740f88e63fff709e8c6))
* promove arquitetura V2 orientada a eventos para main ([0bebf06](https://github.com/the-bifrost/dispatcher/commit/0bebf06de23b603fb1011acd019fceb54041cee0))


### Bug Fixes

* **ci:** usa release-type python no release-please-config.json ([e894f66](https://github.com/the-bifrost/dispatcher/commit/e894f66f3efd76c5c141c51094145a2340a0534c))
* conclui injeção do EventBus, empacotamento do schema.sql e tipagem estrita ([3687328](https://github.com/the-bifrost/dispatcher/commit/3687328c2d6c244f58eff458300f4d37ae7c4679))
