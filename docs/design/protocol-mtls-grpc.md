# Протокол: Node Agent → Control Plane (mTLS + gRPC), v0.3

> **Исторический документ.** Проектная документация v0.3 (ноябрь 2026), по которой строилась система; с тех пор многое изменилось. Текущее устройство — [docs/architecture.md](../architecture.md).
> *Historical design document (v0.3, Nov 2026), Russian only. For the current system see [docs/architecture.md](../architecture.md).*

> ADR-001 §7–§9. Канон wire-формата — `proto/agent.proto` (пакет `dgx.v1`).

## 1. Транспорт и безопасность
- **Транспорт:** gRPC, HTTP/2, TLS 1.3. **Агент сам подключается к CP на порт 18443** и держит одно
  долгоживущее соединение. Входящих портов управления на узле нет. UI/REST API — 8443 (nginx); 80→301.
- **Аутентификация:** mutual TLS. Leaf-сертификаты выдаёт **собственный CA в CP** (ECDSA P-256,
  `/etc/dgx/pki/`). SAN агента `spiffe://dgx.local/node/{node_id}`, CP — `spiffe://dgx.local/cp`
  (SPIFFE-совместимый формат без SPIRE). Root CA pinned на обеих сторонах.
- **Ротация:** leaf агента TTL 30 суток (`DGX_LEAF_TTL_S`), продление на 80% TTL через unary `RotateCredential`.
  Отзыв от срока не зависит: CP проверяет `node.revoked` при каждом подключении.
  Root CA TTL 10 лет; ротация root — явная процедура с перевыпуском leaf (runbook).
- **Секреты в payload** (HF-токен для загрузки весов): шифруются mTLS; дополнительно токен передаётся
  только в команде загрузки и не логируется.
- **Allowlist:** CP принимает соединение только от `node_id` из реестра с `revoked=0`; иначе — разрыв.

## 1.1 Pairing flow (ADR-000 B3)
```
1. UI (admin) POST /api/v1/nodes → {node_id, pairing_code} (24 символа, TTL 900 с, одноразовый).
2. На узле: dgx-agent join --code <pairing_code> --cp https://<cp>:8443
   (агент генерирует ключ локально, POST /api/v1/pair {pairing_code, public_key_pem, hostname}).
3. CP: проверка кода (TTL, одноразовость) → leaf (SAN spiffe://dgx.local/node/<id>, TTL 30 суток) + CA bundle.
4. Агент: mTLS к CP:18443 → Connect (первое сообщение Hello) → поток телеметрии и heartbeat.
5. Повторный pair с тем же кодом → 409; истёкший код → 401.
```

## 2. Сервис (канон: proto/agent.proto)
```proto
service NodeChannel {                                  // агент → CP:18443
  rpc Connect(stream AgentMessage) returns (stream ControlMessage);
  rpc RotateCredential(RotateCredentialRequest) returns (RotateCredentialResponse);
  rpc FetchAgent(FetchAgentRequest) returns (stream AgentChunk);   // бинарник агента для AGENT_UPDATE
}
// AgentMessage.oneof:   hello | heartbeat | telemetry | ack | progress | env_status
// ControlMessage.oneof: welcome | command | cancel
```

## 3. Сообщения (JSON-имена = proto)
```jsonc
Hello          { node_id, agent_version, device_fingerprint, ts_ms, capabilities{gpu_capability, cuda_driver, docker_version} }
Heartbeat      { node_id, ts_ms, models_active }
TelemetryEvent { ts_ms, node_id, gpu_util_pct, gpu_temp_c, soc_temp_c, mem_used, mem_total, mem_used_unmanaged,
                 swap_used, env_overhead_pct, disk_used, disk_total, nvme_temp_c, power_w, power_limit_w, gpus[] }
Command        { id (= operation_id), op: start_model|stop_model|restart_model|reload_model|drain|env_install|env_remove,
                 model? (ModelSpec), env? (EnvInstallSpec), ts_ms }
CommandAck     { command_id, status: accepted|failed|done, error?, ts_ms }      // единственный ACK, идемпотентен по command_id
CommandProgress{ command_id, progress_pct, message, ts_ms }
```

## 4. Семантика и надёжность
- **Heartbeat** каждые 5 с. Нет heartbeat 15 с → узел `degraded`; 30 с → `offline`.
- **Телеметрия:** агент пушит в поток каждые 5 с (настройка 1–10 с); CP экспортирует её в Prometheus
  (`dgx_node_*`). При обрыве — exponential backoff переподключения (1 с → 30 с).
- **Команды:** идемпотентны по `id`; CP повторяет неподтверждённые команды после переподключения;
  агент отвечает `CommandAck` (`accepted` при приёме, `done`/`failed` по завершении) и шлёт
  `CommandProgress` для долгих операций (pull/build образа, загрузка весов).
- **drain** — graceful stop serving-контейнеров узла перед выводом из кластера.
- **Время:** NTP на узлах; все ts — epoch ms, допуск ±1 с.

## 5. Несколько узлов (релиз 1.0: 1–2 узла)
- Размещение per-node: модель целиком на одном узле; CP хранит карту `model → node_id` (`model_node`).
- Потеря узла (offline): CP переводит его модели в `needs_relocation` (ADR-000 §2) и, если на втором
  узле есть fit и `relocation_policy=migrate`, ставит их в `queued` на нём.
- Multi-node inference (NCCL) — вне 1.0 (ADR-001 §5); сообщения пулов (PoolLease/PoolRelease) удалены.

## Обновление агента (AGENT_UPDATE)

1. Агент в `Hello.self_update` говорит, может ли обновить себя: он запущен юнитом systemd и каталог бинарника доступен на
   запись. Иначе — причина в `self_update_note`.
2. CP по кнопке «Обновить» шлёт версию, sha256 и размер файла `<каталог CP>/agent/dist/dgx-agent`. Файл агент берёт через
   `FetchAgent` — то же mTLS-соединение, та же проверка allowlist.
3. Агент сверяет sha256, запускает новый файл с `version`, сохраняет себя как `dgx-agent.prev` и запускает его сторожем
   (`update-guard`) в отдельном юните через `systemd-run`.
4. Сторож подменяет файл, перезапускает юнит агента и 60 с ждёт, пока новый агент получит `Welcome`. Не дождался —
   возвращает прежний файл и снова перезапускает.
5. CP после переподключения повторяет ту же команду. Агент отвечает по `update.json` в каталоге состояния: `ACK_DONE` или
   `ACK_FAILED` с причиной. Нет ответа 3 минуты — операция закрывается как неудачная.

Пока операция идёт, потеря связи с узлом не считается потерей узла: контейнеры моделей работают, перенос не начинается.
