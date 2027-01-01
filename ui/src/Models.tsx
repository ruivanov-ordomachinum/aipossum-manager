import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, atLeast, comfyUrl, fmtAgo, fmtBytes, isComfy, type About, type AccessKey, type Draft, type Engine, type Fit, type GatewayModel, type Latency, type LatencyHist, type Model, type ModelLogs, type ModelMetrics, type ModelRequest, type Node, type Transition, type User } from "./api";
import { errText, ModelForm } from "./ModelForm";
import { usePoll } from "./usePoll";
import { C, Chart, stepFor, windowMs, type WindowKey } from "./Chart";
import { historyErr, useThresholds, WindowTabs } from "./Cluster";
import { locale, tr } from "./i18n";

const ACTIVE = ["queued", "loading", "serving"];
const STATUS_RU: Record<string, string> = {
  draft: tr("черновик"), validated: tr("готова к запуску"), queued: tr("в очереди"), loading: tr("загрузка"), serving: tr("работает"),
  stopped: tr("остановлена"), error: tr("ошибка"), idle: tr("простаивает"), needs_relocation: tr("нужно переместить"),
};

type Doing = "start" | "stop" | "restart";
const DOING: Record<Doing, string> = { start: tr("Запускается…"), stop: tr("Останавливается…"), restart: tr("Перезапускается…") };

/** Кнопка, по которой уже идёт действие: крутится и не нажимается второй раз. */
function Busy({ what }: { what: Doing }) {
  return <button className="btn busy" disabled aria-busy="true"><i className="spin" />{DOING[what]}</button>;
}

const pct = (v?: number) => (v === undefined ? "—" : `${(v * 100).toFixed(0)}%`);
const num = (v?: number, d = 0) => (v === undefined ? "—" : v.toFixed(d));

export function Metrics({ id, onAuthLost }: { id: string; onAuthLost: () => void }) {
  const load = useCallback(() => api.metrics(id), [id]);
  const { data: mm, err } = usePoll<ModelMetrics>(load, 10000, onAuthLost);
  if (err) return <div className="dim small">{tr("метрики:")} {err}</div>;
  if (!mm) return null;
  return (
    <div className="row dim small" style={{ marginTop: 6, flexWrap: "wrap" }}>
      <span>TTFT p50/p95 <b>{num(mm.ttft_p50_ms)}/{num(mm.ttft_p95_ms)} {tr("мс")}</b></span>
      <span>ITL <b>{num(mm.itl_ms, 1)} {tr("мс")}</b></span>
      <span>{tr("генерация")} <b>{num(mm.tokens_per_sec, 1)} {tr("ток/с")}</b></span>
      <span>{tr("в работе/очередь")} <b>{num(mm.active_requests)}/{num(mm.queue_depth)}</b></span>
      <span>prefix-cache <b>{pct(mm.cache_hit_rate)}</b></span>
      <span>KV <b>{pct(mm.kv_cache_usage)}</b></span>
      {mm.spec_acceptance !== undefined && <span>spec-decode <b>{pct(mm.spec_acceptance)}</b></span>}
      <span>{tr("запросов")} <b>{num(mm.requests_total)}</b>{mm.errors_total ? tr(", прервано {0}", mm.errors_total) : ""}</span>
    </div>
  );
}

function ModelCharts({ id, onAuthLost }: { id: string; onAuthLost: () => void }) {
  const [win, setWin] = useState<WindowKey>("1h");
  const ms = windowMs(win);
  const load = useCallback(() => api.modelHistory(id, Date.now() - ms, stepFor(ms)), [id, ms]);
  const { data, err } = usePoll(load, 30000, onAuthLost);
  const th = useThresholds(onAuthLost);
  const d = data ?? [];
  const p = (v: number) => `${v.toFixed(0)} %`;
  return (
    <div style={{ marginTop: 10 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <span className="dim small">{tr("История метрик (Prometheus, шаг")} {stepFor(ms)} {tr("с)")}</span>
        <WindowTabs value={win} onChange={setWin} />
      </div>
      {err ? <div className="no-chart">{historyErr(err)}</div> : (
        <div className="charts3">
          <div><div className="chart-title">{tr("Пропускная способность, ток/с")}</div>
            <Chart data={d} spanMs={ms} yMin={0} series={[
              { key: "tokens_per_sec", label: tr("генерация"), color: C.green },
              { key: "prompt_tokens_per_sec", label: tr("prompt, вкл. prefix-cache"), color: C.blue, right: true }]} /></div>
          <div><div className="chart-title" title={tr("перцентили за 5 мин: при 3–5 запросах p95 фактически равен самому медленному")}>{tr("Задержка, мс")} <span className="dim">{tr("(p95 за 5 мин; при малом трафике ≈ максимум)")}</span></div>
            <Chart data={d} spanMs={ms} yMin={0} series={[
              { key: "ttft_p50_ms", label: "TTFT p50", color: C.blue, fmt: (v) => v.toFixed(0) },
              { key: "ttft_p95_ms", label: "TTFT p95", color: C.warn, fmt: (v) => v.toFixed(0) },
              { key: "tpot_p95_ms", label: "TPOT p95", color: C.purple, fmt: (v) => v.toFixed(1) },
              { key: "itl_ms", label: "ITL", color: C.green }]}
              thresholds={th.ttftWarn ? [{ value: th.ttftWarn, color: C.warn, label: tr("порог p95 {0}", th.ttftWarn) }] : []} /></div>
          <div><div className="chart-title">{tr("Кэш, %")}</div>
            <Chart data={d} spanMs={ms} yMin={0} yMax={100} series={[
              { key: "kv_cache_usage", label: tr("KV занят"), color: C.purple, scale: 100, fmt: p },
              { key: "cache_hit_rate", label: "prefix-cache hit", color: C.green, scale: 100, fmt: p }]}
              thresholds={th.cacheWarn !== undefined ? [{ value: th.cacheWarn * 100, color: C.warn, label: tr("порог hit {0} %", (th.cacheWarn * 100).toFixed(0)) }] : []} /></div>
        </div>
      )}
    </div>
  );
}

function Requests({ id, onAuthLost }: { id: string; onAuthLost: () => void }) {
  const load = useCallback(() => api.requests(id), [id]);
  const { data } = usePoll<ModelRequest[]>(load, 10000, onAuthLost);
  if (!data?.length) return null;
  const sec = (ms?: number) => (ms === undefined ? "—" : tr("{0} с", (ms / 1000).toFixed(ms < 10000 ? 2 : 1)));
  return (
    <table style={{ marginTop: 8 }}>
      <thead><tr><th>{tr("Запрос через шлюз")}</th><th>{tr("Ключ")}</th><th>{tr("Токены вход/выход")}</th><th>TTFT</th><th>{tr("Длительность")}</th><th>{tr("Статус")}</th></tr></thead>
      <tbody>
        {data.map((r) => (
          <tr key={r.request_id}>
            <td className="dim" style={{ width: 160 }}>{fmtAgo(r.ts_ms)}</td>
            <td className="dim">{r.key ?? "—"}</td>
            <td>{r.tokens_in ?? 0} / {r.tokens_out ?? 0}</td>
            <td>{sec(r.ttft_ms)}</td>
            <td>{sec(r.latency_ms)}</td>
            <td className={r.status === "abort" ? "sev-critical" : "dim"} title={r.error}>{r.status === "ok" ? tr("ок") : tr("ошибка")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function weightsText(m: Model): string {
  const w = m.weights;
  if (w.source_kind === "hf") return `HF ${w.hf?.repo}@${w.hf?.revision ?? "main"}${w.hf?.file ? ` / ${w.hf.file}` : ""}`;
  if (w.source_kind === "url") return `URL ${w.url?.url}`;
  return w.local_path ?? "—";
}

/** Чек-лист готовности (mockup-model-config «Статус модели»): веса → окружение → память → сервинг → шлюз. */
function StatusChecklist({ m, fit, engines, gw }: { m: Model; fit: Fit | null; engines?: Engine[]; gw?: GatewayModel[] }) {
  const env = engines?.find((e) => e.env_id === m.engine);
  const w = m.weights;
  const dl = /^(драфт: )?скачивание/.test(m.progress?.raw ?? m.progress?.message ?? "");
  const sp = m.speculative as { method?: string; num_speculative_tokens?: number; n_max?: number; model?: string; draft?: Draft } | undefined;
  const d = sp?.draft;
  const spN = sp?.num_speculative_tokens ?? sp?.n_max;
  const spName = `${sp?.method ?? tr("по config.json драфта")}${spN ? tr(", {0} ток.", spN) : ""}`;
  const spec: [St, string] | null = !sp ? null
    : !d ? ["ok", `${spName}${sp.model ? ` · ${sp.model}` : ""}`]
      : d.source_kind === "local" ? ["ok", tr("{0} · драфт {1}", spName, d.local_path)]
        : (m.progress?.raw ?? m.progress?.message)?.startsWith("драфт: ") ? ["run", m.progress.message]
          : [m.status === "serving" ? "ok" : "todo", tr("{0} · драфт HF {1}@{2}{3} → {4}", spName, d.hf?.repo, d.hf?.revision ?? "main", m.status === "serving" ? "" : tr(" — скачается при запуске"), d.cache_path)];
  type St = "ok" | "run" | "todo" | "bad";
  const weights: [St, string] = w.source_kind === "local" ? ["ok", tr("локально: {0}", w.local_path)]
    : w.downloaded_at_ms ? ["ok", tr("скачаны {0} → {1}", new Date(w.downloaded_at_ms).toLocaleString(locale()), w.cache_path)]
      : dl ? ["run", m.progress!.message] : ["todo", tr("скачаются при запуске в {0}", w.cache_path)];
  const envSt: [St, string] = env?.status === "ready" ? ["ok", `${env.env_id} · ${env.image ?? ""}`]
    : ["bad", tr("{0}: {1} — установите на вкладке «Движки»", m.engine, env?.status ?? tr("не найдено"))];
  const mem: [St, string] = !fit ? ["todo", "—"]
    : [fit.verdict === "nofit" ? "bad" : "ok", tr("{0}: {1}% ёмкости узла", fit.verdict, (fit.fit_ratio * 100).toFixed(0))];
  const serving: [St, string] = m.status === "serving" ? ["ok", tr("порт {0}", m.serving_port)]
    : ACTIVE.includes(m.status) ? ["run", m.progress?.message && !dl ? m.progress.message : tr("запуск…")]
      : m.status === "error" ? ["bad", tr("ошибка запуска (ниже)")] : ["todo", tr("не запущена")];
  const pub = gw?.some((g) => g.model_id === m.id && g.published);
  const gate: [St, string] = pub ? ["ok", tr("опубликована как {0}{1}", m.name, m.aliases?.length ? `, ${m.aliases.join(", ")}` : "")]
    : ["todo", tr("не опубликована")];
  const comfy = isComfy(m.engine);
  const items: [string, St, string][] = comfy
    ? [[tr("Модели ComfyUI"), "ok", w.local_path ?? "—"], [tr("Окружение"), ...envSt], [tr("Память (резерв)"), ...mem], [tr("Сервинг"), ...serving]]
    : [[tr("Веса"), ...weights], ...(spec ? [["Speculative", ...spec] as [string, St, string]] : []),
      [tr("Окружение"), ...envSt], [tr("Память"), ...mem],
      [tr("Сервинг"), ...serving], [tr("Шлюз :4000"), ...gate]];
  const icon = { ok: "✓", run: "◌", todo: "○", bad: "✕" };
  return (
    <div className="checklist">
      {items.map(([t, st, d]) => <div key={t} className={`ck ck-${st}`}><span className="ic">{icon[st]}</span><b>{t}</b><span className="dim">{d}</span></div>)}
    </div>
  );
}

const LAT_WINDOWS = [[300, tr("5 мин")], [900, tr("15 мин")], [3600, tr("1 ч")], [6 * 3600, tr("6 ч")]] as const;
const LAT_KINDS = [["ttft", "TTFT"], ["tpot", "TPOT"], ["queue", tr("Очередь")], ["e2e", tr("Полное время")]] as const;

function fmtMs(v?: number | null) {
  if (v === undefined || v === null) return "—";
  return v >= 1000 ? tr("{0} с", (v / 1000).toFixed(v >= 10000 ? 0 : 1)) : tr("{0} мс", v.toFixed(v < 10 ? 1 : 0));
}

function Histogram({ h }: { h: LatencyHist }) {
  const bs = h.buckets.filter((b, i) => b.count > 0 || (i > 0 && h.buckets[i - 1].count > 0) || (i < h.buckets.length - 1 && h.buckets[i + 1].count > 0));
  const max = Math.max(1, ...bs.map((b) => b.count));
  const all = h.buckets;
  return (
    <div className="hist">
      {bs.map((b) => {
        const i = all.indexOf(b);
        const lo = i > 0 ? all[i - 1].le_ms : 0;
        const inP50 = h.p50_ms !== undefined && b.le_ms !== null && lo !== null && h.p50_ms > lo && h.p50_ms <= b.le_ms;
        const inP95 = h.p95_ms !== undefined && lo !== null && (b.le_ms === null ? h.p95_ms >= lo : h.p95_ms > lo && h.p95_ms <= b.le_ms);
        return (
          <div key={i} className="hcol" title={`${fmtMs(lo)} – ${b.le_ms === null ? "∞" : fmtMs(b.le_ms)}: ${b.count}`}>
            <span className="hn">{b.count || ""}</span>
            <i style={{ height: `${(b.count / max) * 100}%` }} className={inP95 ? "p95" : inP50 ? "p50" : ""} />
            <span className="hl">≤{b.le_ms === null ? "∞" : fmtMs(b.le_ms)}</span>
          </div>
        );
      })}
    </div>
  );
}

function LatencyPanel({ id, onAuthLost }: { id: string; onAuthLost: () => void }) {
  const [win, setWin] = useState<number>(900);
  const [kind, setKind] = useState<(typeof LAT_KINDS)[number][0]>("ttft");
  const load = useCallback(() => api.latency(id, win), [id, win]);
  const { data, err } = usePoll<Latency>(load, 30000, onAuthLost);
  const h = data?.[kind];
  return (
    <div style={{ marginTop: 12 }}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="tabs small">
          {LAT_KINDS.map(([k, l]) => <button key={k} className={kind === k ? "on" : ""} onClick={() => setKind(k)}>{l}</button>)}
        </div>
        <div className="tabs small">
          {LAT_WINDOWS.map(([w, l]) => <button key={w} className={win === w ? "on" : ""} onClick={() => setWin(w)}>{l}</button>)}
        </div>
      </div>
      <div className="chart-title">{tr("Распределение задержки")} {LAT_KINDS.find((x) => x[0] === kind)![1]} {tr("за")} {LAT_WINDOWS.find((x) => x[0] === win)![1]}
        {h && <> {tr("· запросов")} <b>{h.count}</b> · p50 <b>{fmtMs(h.p50_ms)}</b> · p95 <b>{fmtMs(h.p95_ms)}</b>
          {h.count < 20 && <span className="warn"> {tr("· мало запросов: p95 ≈ самый медленный")}</span>}</>}
      </div>
      {err ? <div className="no-chart">{historyErr(err)}</div>
        : !h ? <div className="no-chart">{data ? tr("Запросов за окно не было (или у движка нет гистограмм — llama.cpp).") : "…"}</div>
          : <Histogram h={h} />}
      <div className="legend small"><span><b className="sw p50" />{tr("корзина с p50")}</span><span><b className="sw p95" />{tr("корзина с p95")}</span></div>
    </div>
  );
}

type Tab = "overview" | "metrics" | "settings" | "logs" | "history";
const TABS: [Tab, string][] = [["overview", tr("Обзор")], ["metrics", tr("Метрики")], ["settings", tr("Параметры")], ["logs", tr("Логи")], ["history", tr("История")]];

function Replicas({ m, all, nodes, canEdit, onChanged }: { m: Model; all: Model[]; nodes?: Node[]; canEdit: boolean; onChanged: () => void }) {
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const name = (id?: string) => nodes?.find((n) => n.id === id)?.name ?? id ?? "—";
  if (m.replica_of) {
    const p = all.find((x) => x.id === m.replica_of);
    return <div className="gwp"><b>{tr("Реплика")}</b> {tr("модели")} <b>{p?.display_name || p?.name || m.replica_of}</b>
      <span className="dim"> — {tr("параметры запуска берёт у неё при каждом старте, в шлюзе работает под её именами")}</span></div>;
  }
  const reps = all.filter((x) => x.replica_of === m.id);
  const used = new Set([m.placement_node_id, ...(m.node_ids ?? []), ...reps.flatMap((r) => [r.placement_node_id, ...(r.node_ids ?? [])])]);
  const free = (nodes ?? []).filter((n) => n.status === "online" && !used.has(n.id));
  if (!reps.length && !free.length) return null;
  async function add(node: string) {
    setErr(""); setBusy(true);
    try { await api.createReplica(m.id, node, true); onChanged(); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  }
  return (
    <div className="gwp">
      <b>{tr("Реплики")}</b>{" "}
      {reps.length ? reps.map((r) => <span key={r.id} className="tag"><span className={`dot ${r.status}`} />{r.name} · {name(r.placement_node_id)} · {STATUS_RU[r.status] ?? r.status}</span>)
        : <span className="dim">{tr("нет — копия на другом узле удвоит пропускную способность и переживёт отказ узла")}</span>}
      {canEdit && free.map((n) => <button key={n.id} className="btn" style={{ marginLeft: 8 }} disabled={busy} onClick={() => add(n.id)}>{tr("Добавить реплику на {0}", n.name)}</button>)}
      {canEdit && !!free.length && <div className="dim small" style={{ marginTop: 4 }}>{tr("Реплика запускается сразу. Веса должны лежать на узле по тому же пути (Hugging Face и URL узел скачает сам), окружение — установлено на узле.")}</div>}
      {err && <div className="err small">{err}</div>}
    </div>
  );
}

function Detail({ m, all, canEdit, engines, nodes, about, onChanged, onAuthLost, onChat }: {
  m: Model; all: Model[]; canEdit: boolean; engines?: Engine[]; nodes?: Node[]; about?: About | null; onChanged: () => void; onAuthLost: () => void;
  onChat?: (id: string) => void;
}) {
  const [fit, setFit] = useState<Fit | null>(null);
  const [trans, setTr] = useState<Transition[]>([]);
  const [gw, setGw] = useState<GatewayModel[]>();
  const [edit, setEdit] = useState(false);
  const [tab, setTab] = useState<Tab>("overview");
  useEffect(() => {
    api.fit(m.id).then(setFit).catch((e) => e instanceof ApiError && e.status === 401 && onAuthLost());
    api.transitions(m.id).then(setTr).catch(() => {});
    api.gatewayModels().then(setGw).catch(() => {});
  }, [m.id, m.status, onAuthLost]);
  if (edit && engines && nodes) {
    return <ModelForm engines={engines} nodes={nodes} model={m} onAuthLost={onAuthLost}
      onDone={() => { setEdit(false); onChanged(); }} onCancel={() => setEdit(false)} />;
  }
  const active = ACTIVE.includes(m.status);
  const comfy = isComfy(m.engine);
  const cUrl = comfy ? comfyUrl(about, m.name) : null;
  return (
    <div style={{ padding: "6px 0 10px" }}>
      <div className="tabs small" style={{ marginBottom: 8 }}>
        {TABS.filter(([k]) => !comfy || k !== "metrics").map(([k, l]) => <button key={k} className={tab === k ? "on" : ""} onClick={() => setTab(k)}>{l}</button>)}
        {canEdit && cUrl && m.status === "serving" && <a className="btn primary" style={{ marginLeft: "auto" }} href={cUrl} target="_blank" rel="noopener noreferrer">{tr("Открыть ComfyUI")} ↗</a>}
        {canEdit && onChat && !comfy && m.status === "serving" && <button className="btn" style={{ marginLeft: "auto" }} onClick={() => onChat(m.id)}>{tr("Открыть в чате")}</button>}
        {canEdit && !active && !m.replica_of && <button className="btn" style={{ marginLeft: "auto" }} onClick={() => setEdit(true)}>{tr("Изменить параметры")}</button>}
      </div>
      {tab === "overview" && <>
        <div className="row dim">
          <span>{tr("бюджет")} {fmtBytes(m.budget_bytes)}</span>
          {fit && <span>fit: <b className={`verdict-${fit.verdict}`}>{fit.verdict}</b> ({(fit.fit_ratio * 100).toFixed(0)}{tr("% ёмкости узла,")} {active ? tr("доступно ей") : tr("свободно")} {fmtBytes(fit.available_bytes)})</span>}
          <span>{tr("веса")} {weightsText(m)}</span>
          <label title={tr("при critical-перегреве узла термо-политика не останавливает эту модель")}>
            <input type="checkbox" checked={!!m.protected} disabled={!canEdit}
              onChange={() => api.updateModel(m.id, { protected: !m.protected }).then(onChanged).catch(() => {})} /> {tr("защищена от термо-остановки")}
          </label>
        </div>
        <StatusChecklist m={m} fit={fit} engines={engines} gw={gw} />
        {comfy && <ComfyAccess m={m} about={about} canEdit={canEdit} />}
        {!m.replica_of && !comfy && <GatewayPanel m={m} gw={gw} canEdit={canEdit} onChanged={() => { api.gatewayModels().then(setGw).catch(() => {}); onChanged(); }} />}
        <Replicas m={m} all={all} nodes={nodes} canEdit={canEdit} onChanged={onChanged} />
        {m.error && <div className="err small">{m.error}
          {canEdit && !active && <div style={{ marginTop: 6 }}>{!m.replica_of && <button className="btn" onClick={() => setEdit(true)}>{tr("Исправить параметры и запустить снова")}</button>}
            <button className="btn" style={{ marginLeft: 6 }} onClick={() => setTab("logs")}>{tr("Открыть лог")}</button></div>}</div>}
        {m.status === "serving" && !comfy && <Metrics id={m.id} onAuthLost={onAuthLost} />}
      </>}
      {tab === "metrics" && <>
        {m.status === "serving" && <Metrics id={m.id} onAuthLost={onAuthLost} />}
        <ModelCharts id={m.id} onAuthLost={onAuthLost} />
        {!m.engine.startsWith("llama.cpp") && <LatencyPanel id={m.id} onAuthLost={onAuthLost} />}
      </>}
      {tab === "settings" && <Settings m={m} canOps={canEdit} />}
      {tab === "logs" && (canEdit ? <Logs m={m} /> : <div className="dim">{tr("Логи доступны операторам.")}</div>)}
      {tab === "history" && <>
        <Requests id={m.id} onAuthLost={onAuthLost} />
        <table style={{ marginTop: 8 }}>
          <tbody>
            {trans.map((t, i) => (
              <tr key={i}><td className="dim" style={{ width: 160 }}>{fmtAgo(t.ts_ms)}</td><td>{STATUS_RU[t.from_status] ?? t.from_status} → <b>{STATUS_RU[t.to_status] ?? t.to_status}</b></td><td className="dim" style={{ whiteSpace: "pre-wrap" }}>{t.reason}</td></tr>
            ))}
          </tbody>
        </table>
      </>}
    </div>
  );
}

/** Параметры модели только для чтения + как контейнер фактически запущен (команда и монтирования с узла). */
function Settings({ m, canOps }: { m: Model; canOps: boolean }) {
  const [run, setRun] = useState<ModelLogs | null>(null);
  const [err, setErr] = useState("");
  useEffect(() => {
    if (!canOps) return;
    api.modelLogs(m.id, 10).then(setRun).catch((e) => setErr(errText(e)));
  }, [m.id, m.status, canOps]);
  const sp = m.speculative as Record<string, unknown> | undefined;
  const rows: [string, React.ReactNode][] = [
    [tr("Движок"), m.engine], [tr("Тип нагрузки"), m.task], [tr("Веса"), weightsText(m)],
    [tr("Размер весов"), m.weights.size_bytes ? fmtBytes(m.weights.size_bytes) : "—"],
    [tr("Контекст"), m.context_length ?? "—"], ["KV-cache", m.kv_cache_bytes ? `${fmtBytes(m.kv_cache_bytes)}${m.kv_cache_dtype ? ` · ${m.kv_cache_dtype}` : ""}` : "—"],
    [tr("Параллельных запросов"), m.n_parallel ?? "—"], ["chat_template", m.chat_template ?? tr("из модели")],
    [tr("Квантизация"), m.quant ?? "—"], ["Speculative", sp ? <code>{JSON.stringify(sp)}</code> : tr("выключено")],
    [tr("Генерация по умолчанию"), m.sampling ? <code>{Object.entries(m.sampling).map(([k, v]) => `${k}=${v}`).join(" ")}</code> : tr("из generation_config модели")],
    [tr("Аргументы движка"), m.extra_args?.length ? <code>{m.extra_args.join(" ")}</code> : "—"],
    [tr("Переменные окружения"), Object.keys(m.env ?? {}).length ? <code>{Object.entries(m.env!).map(([k, v]) => `${k}=${v}`).join(" ")}</code> : "—"],
    [tr("Монтирования"), m.mounts?.length ? m.mounts.map((x) => <div key={x.target}><code>{x.source}:{x.target}{x.read_only === false ? ":rw" : ""}</code></div>) : "—"],
    [tr("Узел размещения"), m.placement_node_id ?? tr("авто")], [tr("При потере узла"), m.relocation_policy ?? tr("по умолчанию")],
  ];
  return (
    <div>
      <table><tbody>{rows.map(([k, v]) => <tr key={k}><td className="dim" style={{ width: 200 }}>{k}</td><td>{v}</td></tr>)}</tbody></table>
      {ACTIVE.includes(m.status) && <div className="dim small" style={{ marginTop: 6 }}>{tr("Модель запущена — чтобы изменить параметры, остановите её («Изменить параметры» появится в карточке).")}</div>}
      <div className="fsec" style={{ marginTop: 12 }}>{tr("Как запущен контейнер на узле")}</div>
      {err && <div className="dim small">{err}</div>}
      {run && !run.found && <div className="dim small">{tr("Контейнера модели на узле нет.")}</div>}
      {run?.found && <>
        <div className="dim small">{tr("статус контейнера:")} {run.container_status}{run.started_at ? tr(" · запущен {0}", new Date(run.started_at).toLocaleString(locale())) : ""} {tr("· узел")} {run.node_id}</div>
        <pre className="payload" style={{ whiteSpace: "pre-wrap", wordBreak: "break-all" }}>{run.command}</pre>
        {run.mounts?.length ? <pre className="payload">{run.mounts.join("\n")}</pre> : null}
      </>}
    </div>
  );
}

/** Хвост лога контейнера: обновление, слежение, фильтр, подсветка ошибок, скачать. */
function Logs({ m }: { m: Model }) {
  const [tail, setTail] = useState(500);
  const [lg, setLg] = useState<ModelLogs | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [follow, setFollow] = useState(false);
  const [q, setQ] = useState("");
  const [onlyErr, setOnlyErr] = useState(false);
  const box = useRef<HTMLPreElement>(null);
  useEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight; }, [lg]);
  const load = useCallback(() => {
    setBusy(true);
    api.modelLogs(m.id, tail).then((r) => { setLg(r); setErr(""); }).catch((e) => setErr(errText(e))).finally(() => setBusy(false));
  }, [m.id, tail]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!follow) return;
    const t = setInterval(load, 5000);
    return () => clearInterval(t);
  }, [follow, load]);
  const bad = /(Error|Exception|Traceback|FAILED|CUDA error|out of memory)/;
  const lines = (lg?.text ?? "").split("\n").filter((l) => (!q || l.toLowerCase().includes(q.toLowerCase())) && (!onlyErr || bad.test(l)));
  function download() {
    const a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([lg?.text ?? ""], { type: "text/plain" }));
    a.download = `${m.name}-${new Date().toISOString().slice(0, 19)}.log`;
    a.click();
  }
  return (
    <div>
      <div className="row small" style={{ marginBottom: 6 }}>
        <span className="dim">{tr("строк")}</span>
        <select value={tail} onChange={(e) => setTail(Number(e.target.value))}>{[200, 500, 1000, 5000].map((n) => <option key={n} value={n}>{n}</option>)}</select>
        <button className="btn" disabled={busy} onClick={load}>{busy ? tr("Загружаю…") : tr("Обновить")}</button>
        <label className="check"><input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} /> {tr("следить (5 с)")}</label>
        <input placeholder={tr("фильтр")} value={q} onChange={(e) => setQ(e.target.value)} />
        <label className="check"><input type="checkbox" checked={onlyErr} onChange={(e) => setOnlyErr(e.target.checked)} /> {tr("только ошибки")}</label>
        <button className="btn" disabled={!lg?.text} onClick={download}>{tr("Скачать")}</button>
        {lg && <span className="dim">{lg.container_status ?? ""} · {fmtAgo(lg.ts_ms)}</span>}
      </div>
      {err && <div className="err small">{err}</div>}
      {lg && !lg.found && <div className="dim">{tr("Контейнера модели на узле нет (модель остановлена или запуск не дошёл до контейнера).")}</div>}
      {lg?.found && <pre className="logs" ref={box}>{lines.map((l, i) => <div key={i} className={bad.test(l) ? "log-bad" : undefined}>{l}</div>)}</pre>}
    </div>
  );
}

/** Публикация в шлюзе :4000 (LiteLLM): имя модели для клиентов, псевдонимы, снять с публикации. */
/** ComfyUI: адрес за прокси менеджера и ключи агентов (Bearer) для пакетной работы через API ComfyUI. */
function ComfyAccess({ m, about, canEdit }: { m: Model; about?: About | null; canEdit: boolean }) {
  const url = comfyUrl(about, m.name);
  const [keys, setKeys] = useState<AccessKey[]>();
  const [name, setName] = useState("");
  const [days, setDays] = useState("90");
  const [fresh, setFresh] = useState<AccessKey | null>(null);
  const [err, setErr] = useState("");
  const load = useCallback(() => { if (canEdit) api.accessKeys().then(setKeys).catch((e) => setErr(errText(e))); }, [canEdit]);
  useEffect(load, [load]);
  if (!about) return null;
  if (!url) return <div className="warn small" style={{ marginTop: 8 }}>{tr("Прокси ComfyUI выключен: включите HTTPS дашборда (DGX_CP_TLS_LISTEN) или задайте DGX_COMFY_LISTEN в cp.env.")}</div>;
  const api_ = `${url}api`;
  const mcp = url.replace(/[^/]+\/$/, "mcp");
  return (
    <div className="gwp" style={{ marginTop: 10 }}>
      <div className="fsec">{tr("Доступ к ComfyUI")}</div>
      <div className="small">{tr("Браузер: ")}<a href={url} target="_blank" rel="noopener noreferrer"><code>{url}</code></a>{tr(" — вход тот же, что в дашборде (операторы и администраторы).")}</div>
      <div className="small" style={{ marginTop: 4 }}>{tr("Агенты и скрипты: ")}<code>{api_}</code>{tr(" с заголовком ")}<code>Authorization: Bearer dgxk_…</code>
        {tr(" — разрешены prompt, queue, history, view, upload/image, object_info, interrupt, free и ws; страницы ComfyUI и настройки — нет.")}</div>
      <div className="small" style={{ marginTop: 4 }}>{tr("MCP для агентов: ")}<code>{mcp}</code>{tr(" (HTTP, тот же ключ)")}
        {tr(" — список workflow, параметры, пакетные запуски и результаты. Workflow должен быть сохранён и хотя бы раз запущен в ComfyUI.")}</div>
      {canEdit && <>
        <div className="row small" style={{ marginTop: 8, flexWrap: "wrap" }}>
          <input placeholder={tr("имя ключа, напр. batch-agent")} value={name} onChange={(e) => setName(e.target.value)} />
          <label>{tr("срок, дней")} <input style={{ width: 70 }} value={days} onChange={(e) => setDays(e.target.value.replace(/\D/g, ""))} placeholder={tr("бессрочно")} /></label>
          <button className="btn" disabled={!name.trim()} onClick={() => { setErr(""); api.createAccessKey(name.trim(), days ? Number(days) : undefined)
            .then((k) => { setFresh(k); setName(""); load(); }).catch((e) => setErr(errText(e))); }}>{tr("Создать ключ агента")}</button>
        </div>
        {fresh?.key && <div className="ok small" style={{ marginTop: 6 }}>{tr("Ключ «{0}» — скопируйте сейчас, больше он не покажется:", fresh.name)}<br />
          <code style={{ userSelect: "all", wordBreak: "break-all" }}>{fresh.key}</code>{" "}
          <button className="btn" onClick={() => navigator.clipboard?.writeText(fresh.key!)}>{tr("Копировать")}</button>{" "}
          <button className="btn" onClick={() => setFresh(null)}>{tr("Скрыть")}</button>
          <pre className="payload" style={{ marginTop: 6 }}>{`curl -H "Authorization: Bearer $COMFY_KEY" ${api_}/queue\ncurl -H "Authorization: Bearer $COMFY_KEY" -H "Content-Type: application/json" \\\n  -d @workflow_api.json ${api_}/prompt\n\n# MCP (Claude Code):\nclaude mcp add --transport http comfyui ${mcp} --header "Authorization: Bearer $COMFY_KEY"`}</pre>
          <div className="dim small">{tr("Сертификат порта — тот же, что у дашборда: клиенту нужен корень web-ca.pem (для Node.js — NODE_EXTRA_CA_CERTS).")}</div></div>}
        {err && <div className="err small">{err}</div>}
        {!!keys?.length && <table className="small" style={{ marginTop: 6 }}><tbody>
          {keys.map((k) => <tr key={k.id}><td><b>{k.name}</b> <span className="dim">{k.prefix}…</span></td><td className="dim">{k.owner}</td>
            <td className="dim">{k.last_used_at_ms ? tr("использован {0}", fmtAgo(k.last_used_at_ms)) : tr("не использовался")}</td>
            <td className="dim">{k.expires_at_ms ? tr("до {0}", new Date(k.expires_at_ms).toLocaleDateString(locale())) : tr("бессрочно")}</td>
            <td><button className="btn danger" onClick={() => window.confirm(tr("Отозвать ключ {0}? Агенты с ним перестанут работать.", k.name)) && api.revokeAccessKey(k.id).then(load).catch((e) => setErr(errText(e)))}>{tr("Отозвать")}</button></td></tr>)}
        </tbody></table>}
        <div className="dim small" style={{ marginTop: 4 }}>{tr("Ключ действует для всех экземпляров ComfyUI; он перестаёт работать, если владельца отключат или понизят до viewer.")}</div>
      </>}
    </div>
  );
}

function GatewayPanel({ m, gw, canEdit, onChanged }: { m: Model; gw?: GatewayModel[]; canEdit: boolean; onChanged: () => void }) {
  const mine = (gw ?? []).filter((g) => g.model_id === m.id && g.published);
  const [name, setName] = useState("");
  const [aliases, setAliases] = useState((m.aliases ?? []).join(", "));
  const [mode, setMode] = useState<"" | "publish" | "rename" | "aliases">("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const slug = (v: string) => v.toLowerCase().replace(/[^a-z0-9._-]+/g, "-").slice(0, 64);
  async function run(f: () => Promise<unknown>) {
    setErr(""); setBusy(true);
    try { await f(); setMode(""); onChanged(); } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  }
  const names = [...mine.map((g) => g.name), ...(m.aliases ?? [])];
  const open = (md: typeof mode) => { setErr(""); setMode(md); setName(mine[0]?.name ?? m.name); setAliases((m.aliases ?? []).join(", ")); };
  return (
    <div className="gwp">
      <b>{tr("Шлюз :4000")}</b>{" "}
      {mine.length ? <>{tr("клиенты обращаются по")} {names.map((n) => <code key={n} className="tag">{n}</code>)}
        {ACTIVE.includes(m.status) ? null : <span className="dim"> {tr("— в шлюзе появится, когда модель запущена")}</span>}</>
        : <span className="dim">{tr("не опубликована — клиенты LiteLLM её не видят")}</span>}
      {canEdit && !mode && <span className="row" style={{ display: "inline-flex", marginLeft: 10 }}>
        {mine.length ? <>
          <button className="btn" onClick={() => open("rename")}>{tr("Переименовать")}</button>
          <button className="btn" onClick={() => open("aliases")}>{tr("Псевдонимы")}</button>
          <button className="btn danger" disabled={busy} onClick={() => window.confirm(tr("Снять {0} с публикации? Клиенты перестанут её видеть.", mine[0].name)) && run(async () => { for (const g of mine) await api.unpublish(g.name); })}>{tr("Снять с публикации")}</button>
        </> : <button className="btn primary" onClick={() => open("publish")}>{tr("Опубликовать")}</button>}
      </span>}
      {(mode === "publish" || mode === "rename") && (
        <div className="row" style={{ marginTop: 6 }}>
          <input value={name} onChange={(e) => setName(slug(e.target.value))} placeholder={tr("имя в шлюзе")} style={{ minWidth: 260 }} />
          <button className="btn primary" disabled={busy || !name || (mode === "rename" && name === mine[0]?.name)}
            onClick={() => run(async () => { await api.publish(m.id, name); for (const g of mine) if (g.name !== name) await api.unpublish(g.name); })}>
            {mode === "publish" ? tr("Опубликовать") : tr("Сохранить имя")}</button>
          <button className="btn" onClick={() => setMode("")}>{tr("Отмена")}</button>
        </div>
      )}
      {mode === "aliases" && (
        <div className="row" style={{ marginTop: 6 }}>
          <input value={aliases} onChange={(e) => setAliases(e.target.value)} placeholder="ornith-1.5, …" style={{ minWidth: 320 }} />
          <button className="btn primary" disabled={busy}
            onClick={() => run(() => api.updateModel(m.id, { aliases: aliases.split(",").map((x) => x.trim()).filter(Boolean) }))}>{tr("Сохранить")}</button>
          <button className="btn" onClick={() => setMode("")}>{tr("Отмена")}</button>
        </div>
      )}
      {mode && <div className="dim small" style={{ marginTop: 4 }}>{tr("Изменение перезапускает шлюз (несколько секунд): текущие запросы ко всем моделям прервутся. Старое имя сразу перестанет работать — поменяйте его у клиентов.")}</div>}
      {err && <div className="err small">{err}</div>}
    </div>
  );
}

// реплики — сразу под своей моделью
function ordered(ms?: Model[]): Model[] {
  if (!ms) return [];
  const ids = new Set(ms.map((m) => m.id));
  const out: Model[] = [];
  for (const m of ms) {
    if (m.replica_of && ids.has(m.replica_of)) continue;
    out.push(m, ...ms.filter((r) => r.replica_of === m.id));
  }
  return out;
}

export function Models({ user, onAuthLost, onChat }: { user: User; onAuthLost: () => void; onChat?: (id: string) => void }) {
  const { data: models, err, refresh } = usePoll(api.models, 2000, onAuthLost);
  const loadEngines = useCallback(() => api.engines(), []);
  const { data: engines } = usePoll(loadEngines, 30000, onAuthLost);
  const loadNodes = useCallback(() => api.nodes(), []);
  const { data: nodes } = usePoll(loadNodes, 10000, onAuthLost);
  const nodeName = (id?: string) => (id ? nodes?.find((n) => n.id === id)?.name ?? id.slice(0, 8) : "—");
  const [about, setAbout] = useState<About | null>(null);
  useEffect(() => { api.about().then(setAbout).catch(() => {}); }, []);
  const [open, setOpen] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [created, setCreated] = useState("");
  const [actionErr, setActionErr] = useState("");
  // нажатое действие — пока сервер не ответил и не пришёл следующий список; дальше ход виден по самой модели
  const [pressed, setPressed] = useState<Record<string, { what: Doing; sent: boolean }>>({});
  useEffect(() => setPressed((p) => (Object.values(p).some((x) => x.sent)
    ? Object.fromEntries(Object.entries(p).filter(([, x]) => !x.sent)) : p)), [models]);
  const op = atLeast(user, "operator");

  async function act(f: () => Promise<unknown>, m?: Model, what?: Doing) {
    setActionErr("");
    if (m && what) setPressed((p) => ({ ...p, [m.id]: { what, sent: false } }));
    try {
      await f();
      if (m && what) setPressed((p) => ({ ...p, [m.id]: { what, sent: true } }));
      refresh();
    } catch (e) {
      if (m) setPressed(({ [m.id]: _, ...rest }) => rest);
      setActionErr(errText(e));
    }
  }
  const doing = (m: Model): Doing | undefined =>
    pressed[m.id]?.what ?? (m.stopping ? (m.stopping.action === "stop" ? "stop" : "restart") : undefined);

  return (
    <>
      {op && adding && engines && nodes && <ModelForm engines={engines} nodes={nodes} onAuthLost={onAuthLost}
        onCancel={() => setAdding(false)}
        onDone={(m) => { setAdding(false); setOpen(m.id); setCreated(m.display_name || m.name); refresh(); }} />}
      <div className="panel">
        <h2 className="row" style={{ justifyContent: "space-between" }}>
          <span>{tr("Модели")} <span className="hint">{tr("статус обновляется каждые 2 с")}</span></span>
          {op && !adding && <button className="btn primary" onClick={() => { setAdding(true); setCreated(""); }}>{tr("+ Добавить модель")}</button>}
        </h2>
        {created && !adding && <div className="ok small" style={{ marginBottom: 8 }}>{tr("Модель «")}{created}{tr("» создана — её карточка открыта ниже; параметры меняются кнопкой «Изменить параметры».")}</div>}
        {err && <div className="err">{err}</div>}
        {actionErr && <div className="err small">{actionErr}</div>}
        <table>
          <thead><tr><th>{tr("Модель")}</th><th>{tr("Статус")}</th><th>{tr("Узел")}</th><th>{tr("Движок")}</th><th>{tr("Порт")}</th><th>{tr("Бюджет")}</th><th>{tr("Изменена")}</th>{op && <th />}</tr></thead>
          <tbody>
            {models?.length === 0 && <tr><td colSpan={8} className="dim">{tr("Моделей нет.")}</td></tr>}
            {ordered(models).map((m) => (
              <Fragment key={m.id}>
                <tr>
                  <td className="click" onClick={() => setOpen(open === m.id ? null : m.id)}>
                    {open === m.id ? "▾" : "▸"} {m.replica_of && <span className="dim">↳ </span>}{m.display_name || m.name}
                    {m.replica_of && <span className="tag">{tr("реплика")} · {m.name}</span>}{m.aliases?.map((a) => <span key={a} className="tag">{a}</span>)}
                  </td>
                  <td>{m.stopping
                    ? <span className="nowrap"><span className="dot stopping" />{m.stopping.action === "stop" ? tr("останавливается") : tr("перезапускается")}
                      <span className="dim small"> · {Math.max(0, Math.round((Date.now() - m.stopping.since_ms) / 1000))} {tr("с")}</span></span>
                    : <span className="nowrap"><span className={`dot ${m.status}`} />{STATUS_RU[m.status] ?? m.status}</span>}
                    {m.progress && <div className="prog" title={m.progress.message}><div className="bar"><i style={{ width: `${m.progress.pct}%`, background: "var(--warn)" }} /></div><span className="dim small">{m.progress.message}</span></div>}</td>
                  <td className="nowrap">{nodeName(m.node_ids?.[0])}</td>
                  <td className="dim">{m.engine}</td>
                  <td>{m.serving_port ?? "—"}</td>
                  <td className="nowrap">{fmtBytes(m.budget_bytes)}</td>
                  <td className="dim">{fmtAgo(m.updated_at_ms)}</td>
                  {op && (
                    <td><div className="row nowrap">
                      {doing(m) === "stop" || doing(m) === "start" ? <Busy what={doing(m)!} />
                        : ACTIVE.includes(m.status)
                          ? <button className="btn" onClick={() => act(() => api.stopModel(m.id), m, "stop")}>{tr("Остановить")}</button>
                          : <button className="btn primary" onClick={() => act(() => api.startModel(m.id), m, "start")}>{tr("Запустить")}</button>}
                      {doing(m) === "restart" && <Busy what="restart" />}
                      {m.status === "serving" && !doing(m) && (
                        <button className="btn" title={tr("stop → start на том же узле и порту; изменения конфигурации применятся")}
                          onClick={() => (!m.protected || window.confirm(tr("{0} защищена: её используют клиенты шлюза. Перезапустить? Клиенты увидят ошибки на время загрузки.", m.name)))
                            && act(() => api.restartModel(m.id), m, "restart")}>{tr("Перезапустить")}</button>
                      )}
                      {!ACTIVE.includes(m.status) && !doing(m) && (
                        <button className="btn danger" onClick={() => window.confirm(tr("Удалить {0}?", m.name)) && act(() => api.deleteModel(m.id))}>{tr("Удалить")}</button>
                      )}
                    </div></td>
                  )}
                </tr>
                {open === m.id && <tr><td colSpan={8}><Detail m={m} all={models ?? []} canEdit={op} engines={engines} nodes={nodes} about={about} onChanged={refresh} onAuthLost={onAuthLost} onChat={onChat} /></td></tr>}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
