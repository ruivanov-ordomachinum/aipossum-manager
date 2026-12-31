"""Callback LiteLLM для журнала запросов (ADR-001 §3, B15). Выполняется ВНУТРИ контейнера dgx-gateway, CP его не
импортирует: Gateway кладёт файл рядом с config.yaml, LiteLLM грузит `dgx_log.proxy_handler_instance`.

Пишет одну JSON-строку на запрос в $DGX_REQUEST_LOG (open-append-close: CP забирает файл переименованием).
Только числа и идентификаторы — ни промптов, ни ответов, ни ключей (от ключа — алиас и хеш, как в UI LiteLLM);
у ошибки — код, класс и первые 200 символов сообщения. Любая ошибка глушится: журнал не должен
ломать запрос клиента.
"""

import json
import os

from litellm.integrations.custom_logger import CustomLogger

PATH = os.environ.get("DGX_REQUEST_LOG", "/var/log/dgx-gateway/requests.jsonl")


def _ts(v):
    if v is None:
        return None
    try:
        return float(v.timestamp()) if hasattr(v, "timestamp") else float(v)
    except (TypeError, ValueError):
        return None


class DgxLog(CustomLogger):
    def _write(self, kwargs, ok, start_time, end_time):
        try:
            slo = kwargs.get("standard_logging_object") or {}
            info = ((kwargs.get("litellm_params") or {}).get("model_info") or {})
            start = _ts(slo.get("startTime")) or _ts(start_time)
            end = _ts(slo.get("endTime")) or _ts(end_time)
            first = _ts(slo.get("completionStartTime")) or _ts(kwargs.get("completion_start_time"))
            rec = {
                "id": slo.get("id") or kwargs.get("litellm_call_id"),
                "deployment": slo.get("model_id") or info.get("id"),
                "model_group": slo.get("model_group") or kwargs.get("model"),
                "ts": start, "ttft_s": (first - start) if first and start and first >= start else None,
                "latency_s": (end - start) if end and start else None,
                "tokens_in": slo.get("prompt_tokens") or 0, "tokens_out": slo.get("completion_tokens") or 0,
                "ok": ok and slo.get("status", "success") == "success",
            }
            md = slo.get("metadata") or {}
            rec.update({"key_alias": md.get("user_api_key_alias"), "key_hash": md.get("user_api_key_hash"),
                        "team": md.get("user_api_key_team_alias") or md.get("team_alias"),
                        "client_ip": md.get("requester_ip_address")})
            if not rec["ok"]:
                ei = slo.get("error_information") or {}
                msg = " ".join(str(ei.get("error_message") or slo.get("error_str") or "").split())[:200]
                rec["error"] = " · ".join(str(x) for x in (ei.get("error_code"), ei.get("error_class"), msg) if x)
            if not rec["id"]:
                return
            with open(PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec) + "\n")
        except Exception:  # noqa: BLE001, S110 — журнал не должен ломать запрос
            pass

    async def async_log_success_event(self, kwargs, response_obj, start_time, end_time):
        self._write(kwargs, True, start_time, end_time)

    async def async_log_failure_event(self, kwargs, response_obj, start_time, end_time):
        self._write(kwargs, False, start_time, end_time)


proxy_handler_instance = DgxLog()
