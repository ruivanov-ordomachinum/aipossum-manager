import { useCallback, useState } from "react";
import { api, ApiError, atLeast, fmtAgo, type AlertEvent, type AlertRule, type User } from "./api";
import { usePoll } from "./usePoll";
import { tr } from "./i18n";

const METRIC: Record<string, [string, string]> = {
  gpu_temp_c: [tr("Температура GPU"), "°C"],
  soc_temp_c: [tr("Температура SoC"), "°C"],
  ttft_p95_ms: ["TTFT p95", tr("мс")],
  cache_hit_rate: ["Prefix cache hit rate", tr("доля")],
  error_rate: [tr("Доля прерванных запросов"), tr("доля")],
  node_offline_s: [tr("Узел без связи"), tr("с")],
};
const SEV: Record<string, string> = { info: tr("инфо"), warning: tr("предупреждение"), critical: tr("критично") };
const STATE: Record<string, string> = { active: tr("активно"), acknowledged: tr("подтверждено"), resolved: tr("закрыто") };

function fmtVal(metric: string, v: number) {
  return metric === "cache_hit_rate" || metric === "error_rate" ? `${(v * 100).toFixed(1)} %` : String(Math.round(v * 10) / 10);
}

export function Alerts({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  const load = useCallback(
    () => Promise.all([api.alertEvents("&state=open"), api.alertEvents("&state=resolved"), api.alertRules(), api.nodes(), api.models()]),
    [],
  );
  const { data, err, refresh } = usePoll(load, 10000, onAuthLost);
  const [actionErr, setActionErr] = useState("");
  const [edit, setEdit] = useState<Record<string, string>>({});
  const [open, resolved, rules, nodes, models] = data ?? [[], [], [], [], []];
  const operator = atLeast(user, "operator");
  const admin = atLeast(user, "admin");

  const where = (e: AlertEvent) =>
    (e.node_id && (nodes.find((n) => n.id === e.node_id)?.name ?? e.node_id)) ||
    (e.model_id && (models.find((m) => m.id === e.model_id)?.name ?? e.model_id)) || tr("кластер");

  // «узел без связи»: значение в момент срабатывания (~порог) ничего не говорит — показываем, сколько узел уже молчит
  const value = (e: AlertEvent, closed: boolean) => {
    const seen = e.metric === "node_offline_s" && !closed ? nodes.find((n) => n.id === e.node_id)?.last_seen_ms : undefined;
    if (seen) return tr("нет связи {0} мин / {1} с", Math.max(1, Math.round((Date.now() - seen) / 60000)), fmtVal(e.metric, e.threshold));
    return `${fmtVal(e.metric, e.value)} / ${fmtVal(e.metric, e.threshold)}`;
  };

  async function act(f: () => Promise<unknown>) {
    setActionErr("");
    try {
      await f();
      refresh();
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : String(e));
    }
  }

  function saveThreshold(r: AlertRule) {
    const v = Number(edit[r.id]);
    if (!Number.isFinite(v)) return setActionErr(tr("порог должен быть числом"));
    act(() => api.updateAlertRule(r.id, { threshold: v })).then(() => setEdit(({ [r.id]: _, ...rest }) => rest));
  }

  const events = (list: AlertEvent[], closed: boolean) => (
    <table>
      <thead><tr><th>{tr("Важность")}</th><th>{tr("Метрика")}</th><th>{tr("Где")}</th><th>{tr("Значение / порог")}</th><th>{closed ? tr("Закрыто") : tr("Начало")}</th><th>{tr("Состояние")}</th>{!closed && operator && <th />}</tr></thead>
      <tbody>
        {list.map((e) => (
          <tr key={e.id}>
            <td className={`sev-${e.severity}`}>{SEV[e.severity]}</td>
            <td>{METRIC[e.metric]?.[0] ?? e.metric}</td>
            <td>{where(e)}</td>
            <td>{value(e, closed)}</td>
            <td className="dim">{fmtAgo(closed ? e.resolved_at_ms : e.started_at_ms)}</td>
            <td>{STATE[e.state]}</td>
            {!closed && operator && <td>{e.state === "active" && <button className="btn" onClick={() => act(() => api.ackAlert(e.id))}>{tr("Подтвердить")}</button>}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  );

  return (
    <>
      <div className="panel">
        <h2>{tr("Открытые алерты")} <span className="hint">{tr("из Prometheus раз в 15 с; закрываются сами, когда условие уходит")}</span></h2>
        {err && <div className="err">{err}</div>}
        {actionErr && <div className="err">{actionErr}</div>}
        {open.length ? events(open, false) : <div className="dim">{tr("Нет открытых алертов.")}</div>}
      </div>
      <div className="panel">
        <h2>{tr("Пороги")} <span className="hint">{tr("изменения попадают в правила Prometheus за ≤ 15 с")}</span></h2>
        <table>
          <thead><tr><th>{tr("Метрика")}</th><th>{tr("Важность")}</th><th>{tr("Порог")}</th><th>{tr("Включено")}</th></tr></thead>
          <tbody>
            {rules.map((r) => (
              <tr key={r.id}>
                <td>{METRIC[r.metric]?.[0] ?? r.metric} <span className="dim">{r.id}</span></td>
                <td className={`sev-${r.severity}`}>{SEV[r.severity]}</td>
                <td>
                  {admin ? (
                    <>
                      <input style={{ width: "6em" }} value={edit[r.id] ?? String(r.threshold)}
                        onChange={(ev) => setEdit({ ...edit, [r.id]: ev.target.value })} />{" "}
                      <span className="dim">{METRIC[r.metric]?.[1]}</span>{" "}
                      {edit[r.id] !== undefined && edit[r.id] !== String(r.threshold) &&
                        <button className="btn" onClick={() => saveThreshold(r)}>{tr("Сохранить")}</button>}
                    </>
                  ) : <>{r.threshold} <span className="dim">{METRIC[r.metric]?.[1]}</span></>}
                </td>
                <td>
                  <input type="checkbox" checked={r.enabled} disabled={!admin}
                    onChange={() => act(() => api.updateAlertRule(r.id, { enabled: !r.enabled }))} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {resolved.length > 0 && (
        <div className="panel">
          <h2>{tr("История")} <span className="hint">{tr("последние закрытые")}</span></h2>
          {events(resolved.slice(0, 30), true)}
        </div>
      )}
    </>
  );
}
