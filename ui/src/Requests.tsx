import { useCallback, useState } from "react";
import { api, atLeast, fmtAgo, type GatewayKey, type GatewayKeyCreated, type GatewayRoute, type RouteTarget, type ModelRequest, type RequestPage, type User } from "./api";
import { usePoll } from "./usePoll";
import { locale, tr } from "./i18n";

/** Журнал запросов через шлюз (:4000): все модели, 7 дней. Тексты запросов не хранятся — только метаданные. */
const RANGES: [string, number][] = [[tr("1 час"), 3600e3], [tr("24 часа"), 86400e3], [tr("7 дней"), 7 * 86400e3]];
const sec = (ms?: number) => (ms === undefined ? "—" : tr("{0} с", (ms / 1000).toFixed(ms < 10000 ? 2 : 1)));

export function RequestsPage({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  return <>{<RequestLog onAuthLost={onAuthLost} />}{atLeast(user, "admin") && <><GatewayKeys onAuthLost={onAuthLost} /><GatewayRoutes onAuthLost={onAuthLost} /></>}</>;
}

function RequestLog({ onAuthLost }: { onAuthLost: () => void }) {
  const [range, setRange] = useState(86400e3);
  const [model, setModel] = useState("");
  const [key, setKey] = useState("");
  const [status, setStatus] = useState("");
  const [older, setOlder] = useState<ModelRequest[]>([]);
  const [next, setNext] = useState<number | null | undefined>();
  const [open, setOpen] = useState<string | null>(null);
  const q = { model_id: model, key, status, from: undefined as number | undefined };
  const load = useCallback(
    () => Promise.all([api.allRequests({ ...q, from: Date.now() - range, limit: 100 }), api.models()]),
    [range, model, key, status],
  );
  const { data, err } = usePoll<[RequestPage, Awaited<ReturnType<typeof api.models>>]>(load, 15000, onAuthLost);
  const [page, models] = data ?? [undefined, []];
  const reset = <T,>(set: (v: T) => void) => (v: T) => { set(v); setOlder([]); setNext(undefined); };
  const more = () => {
    const before = next === undefined ? page?.next_before : next;
    if (!before) return;
    api.allRequests({ ...q, from: Date.now() - range, before, limit: 100 })
      .then((p) => { setOlder((o) => [...o, ...p.items]); setNext(p.next_before ?? null); });
  };
  const rows = [...(page?.items ?? []), ...older];
  const hasMore = next === undefined ? !!page?.next_before : !!next;
  const s = page?.summary;
  return (
    <div className="panel requests">
      <h2 className="row" style={{ justifyContent: "space-between" }}>
        <span>{tr("Запросы через шлюз")} <span className="hint">{tr(":4000, все модели; хранится 7 дней; тексты запросов не сохраняются; обновление раз в 15 с")}</span></span>
      </h2>
      <div className="row" style={{ marginBottom: 10 }}>
        <select value={range} onChange={(e) => reset(setRange)(Number(e.target.value))}>
          {RANGES.map(([l, v]) => <option key={v} value={v}>{l}</option>)}
        </select>
        <select value={model} onChange={(e) => reset(setModel)(e.target.value)}>
          <option value="">{tr("все модели")}</option>
          {models.map((m) => <option key={m.id} value={m.id}>{m.display_name || m.name}</option>)}
        </select>
        <select value={key} onChange={(e) => reset(setKey)(e.target.value)}>
          <option value="">{tr("все ключи")}</option>
          {page?.keys.map((k) => <option key={k.key} value={k.key}>{k.key} ({k.n})</option>)}
          {key && !page?.keys.some((k) => k.key === key) && <option value={key}>{key}</option>}
        </select>
        <select value={status} onChange={(e) => reset(setStatus)(e.target.value)}>
          <option value="">{tr("все статусы")}</option><option value="ok">{tr("успешные")}</option><option value="abort">{tr("ошибки")}</option>
        </select>
        {s && <span className="dim">
          {s.requests} {tr("запросов ·")} <span className={s.errors ? "sev-critical" : ""}>{s.errors} {tr("ошибок")}</span> {tr("· токены")} {s.tokens_in.toLocaleString(locale())} / {s.tokens_out.toLocaleString(locale())}
        </span>}
      </div>
      {err && <div className="err">{err}</div>}
      {page && !rows.length && <div className="dim">{tr("Нет запросов за выбранный период.")}</div>}
      {!!rows.length && (
        <div style={{ overflowX: "auto" }}>
          <table style={{ whiteSpace: "nowrap" }}>
            <thead><tr><th>{tr("Время")}</th><th>{tr("Модель")}</th><th>{tr("Ключ")}</th><th>{tr("Клиент")}</th><th className="num">{tr("Токены вход/выход")}</th>
              <th className="num">TTFT</th><th className="num">{tr("Длительность")}</th><th>{tr("Статус")}</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.request_id} onClick={() => setOpen(open === r.request_id ? null : r.request_id)} style={{ cursor: "pointer" }}>
                  <td className="dim" title={new Date(r.ts_ms).toLocaleString(locale())}>{fmtAgo(r.ts_ms)}</td>
                  <td>{r.model_name ?? r.model_id}</td>
                  <td>{r.key ?? "—"}{r.team && <span className="dim"> · {r.team}</span>}</td>
                  <td className="dim">{r.client_ip ?? "—"}</td>
                  <td className="num">{r.tokens_in ?? 0} / {r.tokens_out ?? 0}</td>
                  <td className="num">{sec(r.ttft_ms)}</td>
                  <td className="num">{sec(r.latency_ms)}</td>
                  <td className={r.status === "abort" ? "sev-critical" : "dim"}>
                    {r.status === "ok" ? tr("ок") : tr("ошибка")}
                    {r.error && (open === r.request_id
                      ? <div className="dim" style={{ fontWeight: 400, maxWidth: 420, whiteSpace: "normal" }}>{r.error}</div>
                      : <span className="dim" style={{ fontWeight: 400 }}> · {r.error.split(" · ").slice(0, 2).join(" · ")}</span>)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {hasMore && <button className="btn" style={{ marginTop: 8 }} onClick={more}>{tr("Показать ещё")}</button>}
    </div>
  );
}

/** Виртуальные ключи шлюза (LiteLLM): создать, ротировать (старый живёт ещё час), отозвать. Секрет — один раз. */
function GatewayKeys({ onAuthLost }: { onAuthLost: () => void }) {
  const load = useCallback(() => Promise.all([api.gatewayKeys(), api.gatewayModels()]), []);
  const { data, err, refresh } = usePoll(load, 30000, onAuthLost);
  const [keys, models] = data ?? [[], []];
  const [name, setName] = useState("");
  const [scopes, setScopes] = useState<string[]>([]);
  const [fresh, setFresh] = useState<GatewayKeyCreated | null>(null);
  const [actionErr, setActionErr] = useState("");
  const act = (f: () => Promise<GatewayKeyCreated | void>) => {
    setActionErr("");
    f().then((r) => { if (r) setFresh(r); refresh(); }).catch((e) => setActionErr(e instanceof Error ? e.message : String(e)));
  };
  const names = models.flatMap((m) => [m.name, ...(m.aliases ?? [])]);
  const when = (k: GatewayKey) => k.expires_at_ms
    ? (k.expires_at_ms < Date.now() ? <span className="bad">{tr("истёк")}</span> : <span className="warn">{tr("истекает")} {new Date(k.expires_at_ms).toLocaleTimeString(locale())}</span>)
    : <span className="dim">{tr("бессрочный")}</span>;
  return (
    <div className="panel">
      <h2>{tr("Ключи шлюза")} <span className="hint">{tr("виртуальные ключи LiteLLM для клиентов :4000 (приложения, агенты); секрет показывается один раз")}</span></h2>
      {err && <div className="err">{err}</div>}
      {actionErr && <div className="err">{actionErr}</div>}
      {fresh && (
        <div className="panel" style={{ borderColor: "var(--warn)" }}>
          <div>{tr("Ключ")} <b>{fresh.name}</b> {tr("— скопируйте сейчас, больше он показан не будет:")}</div>
          <div className="row" style={{ marginTop: 6 }}>
            <code style={{ userSelect: "all", wordBreak: "break-all" }}>{fresh.key}</code>
            <button className="btn" onClick={() => navigator.clipboard?.writeText(fresh.key)}>{tr("Копировать")}</button>
            <button className="btn" onClick={() => setFresh(null)}>{tr("Готово")}</button>
          </div>
        </div>
      )}
      {keys.length > 0 && (
        <div style={{ overflowX: "auto" }}>
          <table style={{ whiteSpace: "nowrap" }}>
            <thead><tr><th>{tr("Имя")}</th><th>{tr("Секрет")}</th><th>{tr("Модели")}</th><th>{tr("Создан")}</th><th>{tr("Срок")}</th><th>{tr("Последний запрос")}</th><th /></tr></thead>
            <tbody>
              {keys.map((k) => (
                <tr key={k.id}>
                  <td>{k.name}{k.blocked && <span className="bad"> {tr("· заблокирован")}</span>}</td>
                  <td className="dim">{k.hint ?? "—"}</td>
                  <td>{k.scopes.length ? k.scopes.join(", ") : <span className="dim">{tr("все")}</span>}</td>
                  <td className="dim">{k.created_at_ms ? fmtAgo(k.created_at_ms) : "—"}{k.created_by && ` · ${k.created_by}`}</td>
                  <td>{when(k)}</td>
                  <td className="dim">{k.last_used_at_ms ? fmtAgo(k.last_used_at_ms) : "—"}</td>
                  <td className="row">
                    {!k.expires_at_ms && <button className="btn" onClick={() => window.confirm(tr("Ротировать «{0}»? Будет выдан новый секрет; старый проработает ещё час — замените его у клиента.", k.name)) && act(() => api.rotateGatewayKey(k.id))}>{tr("Ротировать")}</button>}
                    <button className="btn danger" onClick={() => window.confirm(tr("Отозвать «{0}»? Клиенты с этим ключом сразу получат 401.", k.name)) && act(() => api.revokeGatewayKey(k.id))}>{tr("Отозвать")}</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <div className="row" style={{ marginTop: 10 }}>
        <input placeholder={tr("имя ключа")} value={name} onChange={(e) => setName(e.target.value)} />
        <select multiple value={scopes} onChange={(e) => setScopes([...e.target.selectedOptions].map((o) => o.value))} style={{ minWidth: 160 }} title={tr("пусто — все модели")}>
          {names.map((n) => <option key={n} value={n}>{n}</option>)}
        </select>
        <button className="btn primary" disabled={!name.trim()} onClick={() => act(() => api.createGatewayKey(name.trim(), scopes).then((r) => { setName(""); setScopes([]); return r; }))}>{tr("Выдать ключ")}</button>
        <span className="dim small">{tr("модели не выбраны — доступ ко всем")}</span>
      </div>
    </div>
  );
}

/** Маршруты шлюза: новое имя → несколько моделей с весами; order 2+ — запасные (fallback, когда основные недоступны). */
function GatewayRoutes({ onAuthLost }: { onAuthLost: () => void }) {
  const load = useCallback(() => Promise.all([api.gatewayRoutes(), api.gatewayModels()]), []);
  const { data, err, refresh } = usePoll<[GatewayRoute[], Awaited<ReturnType<typeof api.gatewayModels>>]>(load, 30000, onAuthLost);
  const [routes, models] = data ?? [[], []];
  const [alias, setAlias] = useState("");
  const [targets, setTargets] = useState<RouteTarget[]>([{ name: "", weight: 1, order: 1 }]);
  const [actionErr, setActionErr] = useState("");
  const names = models.flatMap((m) => [m.name, ...(m.aliases ?? [])]);
  const act = (f: () => Promise<unknown>) => { setActionErr(""); f().then(refresh).catch((e) => setActionErr(e instanceof Error ? e.message : String(e))); };
  const set = (i: number, p: Partial<RouteTarget>) => setTargets(targets.map((t, j) => (j === i ? { ...t, ...p } : t)));
  const desc = (t: RouteTarget) => tr("{0} · вес {1}{2}", t.name, t.weight, (t.order ?? 1) > 1 ? tr(" · запасная ({0})", t.order) : "");
  return (
    <div className="panel">
      <h2>{tr("Маршруты шлюза")} <span className="hint">{tr("одно имя → несколько моделей: веса делят трафик, order 2+ — запасные, когда основные недоступны")}</span></h2>
      {err && <div className="err">{err}</div>}
      {actionErr && <div className="err">{actionErr}</div>}
      {routes.length > 0 && (
        <table>
          <thead><tr><th>{tr("Имя")}</th><th>{tr("Цели")}</th><th /></tr></thead>
          <tbody>{routes.map((r) => (
            <tr key={r.id}><td>{r.alias}</td><td>{r.targets.map(desc).join("; ")}</td>
              <td><button className="btn danger" onClick={() => window.confirm(tr("Удалить маршрут «{0}»? Клиенты с этим именем получат ошибку.", r.alias)) && act(() => api.deleteGatewayRoute(r.id))}>{tr("Удалить")}</button></td></tr>
          ))}</tbody>
        </table>
      )}
      <div className="row" style={{ marginTop: 10, alignItems: "flex-start" }}>
        <input placeholder={tr("имя маршрута (a-z0-9-)")} value={alias} onChange={(e) => setAlias(e.target.value)} />
        <div>
          {targets.map((t, i) => (
            <div className="row" key={i} style={{ marginBottom: 6 }}>
              <select value={t.name} onChange={(e) => set(i, { name: e.target.value })}>
                <option value="">{tr("модель…")}</option>{names.map((n) => <option key={n} value={n}>{n}</option>)}
              </select>
              <label className="dim small">{tr("вес")} <input type="number" min={0} max={1} step={0.1} value={t.weight} style={{ width: 70 }} onChange={(e) => set(i, { weight: Number(e.target.value) })} /></label>
              <label className="dim small">order <input type="number" min={1} max={9} value={t.order ?? 1} style={{ width: 56 }} onChange={(e) => set(i, { order: Number(e.target.value) })} /></label>
              {targets.length > 1 && <button className="btn" onClick={() => setTargets(targets.filter((_, j) => j !== i))}>×</button>}
            </div>
          ))}
          <button className="btn" onClick={() => setTargets([...targets, { name: "", weight: 1, order: 2 }])}>{tr("+ цель")}</button>
        </div>
        <button className="btn primary" disabled={!alias || targets.some((t) => !t.name)}
          onClick={() => act(() => api.createGatewayRoute(alias, targets).then(() => { setAlias(""); setTargets([{ name: "", weight: 1, order: 1 }]); }))}>{tr("Создать")}</button>
      </div>
    </div>
  );
}
