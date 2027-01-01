# Интеграции: аутентификация (локальная + Keycloak OIDC) и Hugging Face (v0.3, ADR-001 §4)

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

## A. Аутентификация API/UI

### A.1. Локальные пользователи (обязательно)
- **Хранение:** таблица `app_user` (`username`, `password_hash` argon2id, `role` viewer|operator|admin,
  `disabled`). Первый admin создаётся установщиком: `dgx-cp create-admin --username <name>` (пароль
  вводится интерактивно, в конфиг не пишется).
- **Вход:** `POST /api/v1/auth/login {username, password}` → `200 {access_token, expires_ms, user}` +
  `Set-Cookie: dgx_session` (HttpOnly, Secure, SameSite=Strict). UI работает по cookie, скрипты — по JWT
  (`Authorization: Bearer`, TTL 15 мин); на самом узле — `dgx-cp admin-token`. `X-Api-Key` не реализован.
- **Защита:** rate-limit 5 неудачных попыток / 5 мин на пользователя и IP (→ 429), пароль ≥ 12 символов,
  сессии отзываются при смене пароля, роли или блокировке. Последнего активного admin нельзя
  отключить или удалить (409).
- **Выход:** `POST /api/v1/auth/logout` отзывает сессию; `GET /api/v1/auth/me` — текущий пользователь.

### A.2. Внешний Keycloak (опционально)
- **Протокол:** OIDC Authorization Code + PKCE. Включается заполнением `settings.oidc_issuer` и
  `settings.oidc_client_id` (секрет клиента — `api_secret`).
- **Поток:** `GET /api/v1/auth/oidc/login` → Keycloak → `GET /api/v1/auth/oidc/callback` → CP проверяет
  `iss`, `aud`, подпись (JWKS), срок; создаёт или обновляет `app_user` с `source=oidc` и выдаёт ту же
  session-cookie, что и локальный вход.
- **Роли:** маппинг ролей realm → viewer/operator/admin в `settings.oidc_role_map`; пользователь без
  подходящей роли получает 403.
- **Недоступность Keycloak:** вход через OIDC временно не работает, локальный вход и действующие сессии
  продолжают работать (break-glass admin).
- **Bearer от Keycloak:** API принимает и JWT Keycloak (проверка по JWKS) — для сервисов, которые уже
  получают токены в Keycloak.

## B. Hugging Face API-ключ — загрузка весов
- **Хранение:** токен — запись `hf_token` (`secret_cipher`, AES-256-GCM, master key ADR-000 §6); API
  отдаёт только `id` и `name`. Управление: `GET/POST /api/v1/hf/tokens`, `DELETE /api/v1/hf/tokens/{id}`
  (409, если токен используется моделью).
- **Ссылка из модели:** `weights.hf.token_name`; без него загрузка анонимная (публичные репозитории).
- **Загрузка агентом** (`source_kind=hf`):
  1. CP расшифровывает токен и передаёт его агенту только в команде запуска (`WeightsSpec.hf_token`);
  2. агент запрашивает метаданные репозитория (`/api/models/{repo}/revision/{rev}`) — размер, список файлов, sha256;
  3. `mode=snapshot` — все файлы ревизии (safetensors, config, tokenizer) для vLLM; `mode=file` — один файл (GGUF);
  4. докачка, проверка sha256, кэш в `/var/lib/dgx/models/{repo}@{revision}/`; повторный запуск — из кэша без токена.
- **Ошибки:** 401 от HF → модель в `error` с причиной «токен недействителен»; 429 → backoff.
- **Безопасность:** токен не логируется и не сохраняется на узле.

## C. Совместное использование
Аутентификация защищает управляющую поверхность (API/UI). HF-токены — только для исходящей загрузки
весов. Ключи LiteLLM Gateway (`/api/v1/gateway/keys`) — отдельная сущность для клиентов инференса
(RT-28).
