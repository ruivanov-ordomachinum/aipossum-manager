// Обзор кластера (mockup-cluster.html, RT-3): KPI, карточки узлов с live-телеметрией, график нагрузки, активные модели.
import { useCallback, useState } from "react";
import { api, fmtAgo, fmtBytes, type AlertRule, type Bucket, type Model, type ModelMetrics, type Node, type SplitMetric, type User } from "./api";
import { C, Chart, palette, Sparkline, stepFor, WINDOWS, windowMs, type Series, type Threshold, type WindowKey } from "./Chart";
import { usePoll } from "./usePoll";
import { tr } from "./i18n";

const GiB = 2 ** 30;
const rule = (rules: AlertRule[] | undefined, metric: string, sev: string) =>
  rules?.find((r) => r.metric === metric && r.severity === sev && r.enabled)?.threshold;

/** Пороги из правил алертов: цвет значения (выше warning — жёлтый, выше critical — красный). */
export function useThresholds(onAuthLost: () => void) {
  const load = useCallback(() => api.alertRules(), []);
  const { data: rules } = usePoll(load, 60000, onAuthLost);
  return {
    tempWarn: rule(rules, "gpu_temp_c", "warning") ?? 75,
    tempCrit: rule(rules, "gpu_temp_c", "critical") ?? 85,
    // SoC — свои пороги (горячая точка корпуса, выше GPU); без warning-правила — critical − 5, как в CP
    socCrit: rule(rules, "soc_temp_c", "critical") ?? 97,
    socWarn: rule(rules, "soc_temp_c", "warning") ?? (rule(rules, "soc_temp_c", "critical") ?? 97) - 5,
    ttftWarn: rule(rules, "ttft_p95_ms", "warning"),
    cacheWarn: rule(rules, "cache_hit_rate", "warning"),
  };
}
type Th = ReturnType<typeof useThresholds>;

const tempCls = (v: number | undefined, th: Th) => (v === undefined ? "" : v >= th.tempCrit ? "bad" : v >= th.tempWarn ? "warn" : "");
const socCls = (v: number | undefined, th: Th) => (v === undefined ? "" : v >= th.socCrit ? "bad" : v >= th.socWarn ? "warn" : "");
/** Худший из уровней GPU и SoC — каждый по своим порогам. */
const nodeTempCls = (gpu: number | undefined, soc: number | undefined, th: Th) => {
  const a = tempCls(gpu, th), b = socCls(soc, th);
  return a === "bad" || b === "bad" ? "bad" : a === "warn" || b === "warn" ? "warn" : "";
};
const fmt = (v: number | undefined, d = 0, unit = "") => (v === undefined ? "—" : `${v.toFixed(d)}${unit}`);

function Stat({ label, value, sub, cls = "" }: { label: string; value: string; sub?: string; cls?: string }) {
  return (
    <div className="stat">
      <div className="label">{label}</div>
      <div className={`val ${cls}`}>{value}</div>
      {sub && <div className="sub">{sub}</div>}
    </div>
  );
}

function Bar({ used, total, color = C.green }: { used?: number; total?: number; color?: string }) {
  const p = used !== undefined && total ? Math.min(100, (used / total) * 100) : 0;
  return <div className="bar"><i style={{ width: `${p}%`, background: color }} /></div>;
}

function Metric({ title, value, right, children }: { title: string; value: React.ReactNode; right?: string; children?: React.ReactNode }) {
  return (
    <div className="metric">
      <div className="mt"><span>{title}</span>{right && <span>{right}</span>}</div>
      <div className="mv">{value}</div>
      {children}
    </div>
  );
}

function NodeCard({ n, models, th, onAuthLost }: { n: Node; models: Model[]; th: Th; onAuthLost: () => void }) {
  const load = useCallback(() => api.nodeHistory(n.id, Date.now() - 3600e3, 60), [n.id]);
  const { data: hist } = usePoll<Bucket[]>(load, 60000, onAuthLost);
  const t = n.telemetry;
  const here = models.filter((m) => m.node_ids?.includes(n.id) && ["queued", "loading", "serving"].includes(m.status));
  const memP = t?.memory_used && t.memory_total ? t.memory_used / t.memory_total : 0;
  const gpuSpark = (hist ?? []).map((b) => b.gpu_utilization_percent).filter((v): v is number => v !== undefined);
  return (
    <div className="node">
      <div className="head">
        <span className={`dot ${n.status}`} />
        <b>{n.name}</b>{n.is_cp && <span className="tag">CP</span>}
        <span className="dim small" style={{ marginLeft: "auto" }}>{n.gpu_capability ? `sm ${n.gpu_capability} · ` : ""}{fmtAgo(n.last_seen_ms)}</span>
      </div>
      {!t ? (
        <div className="body dim">{n.status === "offline" ? tr("нет связи с агентом") : tr("телеметрии ещё нет")}</div>
      ) : (
        <div className="body">
          <div className="metric-row">
            <Metric title="GPU" value={fmt(t.gpu_utilization_percent, 0, " %")} right={tr("за 1 ч")}>
              <Sparkline values={gpuSpark} max={100} />
            </Metric>
            <Metric title={tr("Температура")} value={
              <><span className={tempCls(t.gpu_temperature, th)}>GPU {fmt(t.gpu_temperature, 0, "°")}</span>
                {" · "}<span className={socCls(t.soc_temperature, th)}>SoC {fmt(t.soc_temperature, 0, "°")}</span></>
            } right={tr("крит. GPU {0}° · SoC {1}°", th.tempCrit, th.socCrit)}>
              <Bar used={Math.max(t.gpu_temperature ?? 0, t.soc_temperature ?? 0)} total={100}
                color={nodeTempCls(t.gpu_temperature, t.soc_temperature, th) === "bad" ? C.bad
                  : nodeTempCls(t.gpu_temperature, t.soc_temperature, th) === "warn" ? C.warn : C.green} />
            </Metric>
          </div>
          <div className="metric-row">
            <Metric title={tr("Память (общая CPU+GPU)")} value={`${fmtBytes(t.memory_used)} / ${fmtBytes(t.memory_total)}`} right={`${(memP * 100).toFixed(0)} %`}>
              <Bar used={t.memory_used} total={t.memory_total} color={memP > 0.95 ? C.bad : memP > 0.85 ? C.warn : C.blue} />
            </Metric>
            <Metric title={tr("Диск")} value={`${fmtBytes(t.disk_used)} / ${fmtBytes(t.disk_total)}`}
              right={t.disk_used && t.disk_total ? `${((t.disk_used / t.disk_total) * 100).toFixed(0)} %` : undefined}>
              <Bar used={t.disk_used} total={t.disk_total} color={C.purple} />
            </Metric>
          </div>
          <div className="row dim small">
            <span>CPU <b>{fmt(t.cpu_utilization_percent, 0, " %")}</b>{t.load1 !== undefined ? ` · load ${t.load1.toFixed(2)}` : ""}</span>
            <span>{tr("питание")} <b>{fmt(t.power_usage, 0, tr(" Вт"))}</b>{t.power_limit ? tr(" из {0}", t.power_limit.toFixed(0)) : ""}</span>
            {t.power_brake_reason && <span className="warn">{tr("троттлинг:")} {t.power_brake_reason}</span>}
            {t.swap_used ? <span>swap {fmtBytes(t.swap_used)}</span> : null}
            <span>{tr("моделей:")} <b>{here.length}</b>{here.length ? ` (${here.map((m) => m.name).join(", ")})` : ""}</span>
          </div>
        </div>
      )}
    </div>
  );
}

/** Вкладки «Нагрузки кластера»: по линии на узел (ток/с — на модель@узел) + пунктир «кластер». */
const TABS: { key: SplitMetric; label: string; unit: string; yMax?: number; scale?: number; total?: string;
  fmt: (v: number) => string }[] = [
  { key: "gpu", label: "GPU %", unit: "%", yMax: 100, total: tr("кластер, среднее"), fmt: (v) => `${v.toFixed(0)} %` },
  { key: "cpu", label: "CPU %", unit: "%", yMax: 100, total: tr("кластер, среднее"), fmt: (v) => `${v.toFixed(0)} %` },
  // у памяти линии «сумма» нет: шкала — объём одного узла, сумма вылезла бы за неё
  { key: "mem", label: tr("Память"), unit: "GiB", scale: 1 / GiB, fmt: (v) => `${v.toFixed(1)} GiB` },
  { key: "temp", label: tr("Температура"), unit: "°C", fmt: (v) => `${v.toFixed(0)}°` },
  { key: "power", label: tr("Питание"), unit: tr("Вт"), total: tr("кластер, сумма"), fmt: (v) => tr("{0} Вт", v.toFixed(0)) },
  { key: "tps", label: tr("ток/с"), unit: tr("ток/с"), total: tr("кластер, сумма"), fmt: (v) => v.toFixed(1) },
];

/** Цвет держится за сущность: узлы — по имени, модели — по имени; новая сущность не перекрашивает прежние. */
const colorOf = (names: string[], name: string) => {
  const i = [...new Set(names)].sort().indexOf(name);
  return palette()[(i < 0 ? names.length : i) % palette().length];
};

export function WindowTabs({ value, onChange }: { value: WindowKey; onChange: (k: WindowKey) => void }) {
  return (
    <div className="tabs small">
      {WINDOWS.map((w) => <button key={w.key} className={value === w.key ? "on" : ""} onClick={() => onChange(w.key)}>{w.label}</button>)}
    </div>
  );
}

export function historyErr(err: string) {
  return /Prometheus/i.test(err) || /503/.test(err) ? tr("История недоступна: Prometheus не настроен или не отвечает.") : err;
}

function LoadChart({ th, nodes, models, onAuthLost }: { th: Th; nodes: Node[]; models: Model[]; onAuthLost: () => void }) {
  const [tab, setTab] = useState<SplitMetric>(TABS[0].key);
  const [win, setWin] = useState<WindowKey>("1h");
  const ms = windowMs(win);
  const load = useCallback(() => api.clusterHistorySplit(tab, Date.now() - ms, stepFor(ms)), [tab, ms]);
  const { data, err } = usePoll(load, 30000, onAuthLost);
  const t = TABS.find((x) => x.key === tab)!;
  const nodeNames = nodes.map((n) => n.name);
  const modelNames = models.map((m) => m.display_name || m.name);
  // данные прошлой вкладки до ответа на новую — не рисуем (ключи рядов другие)
  const cur = data?.metric === tab ? data : undefined;
  const firstNode = new Map<string, string>();         // та же модель на втором узле — пунктиром
  const series: Series[] = (cur?.series ?? []).map((x) => {
    const isModel = x.model !== undefined;
    const dash = isModel && firstNode.has(x.model!) && firstNode.get(x.model!) !== x.node ? [6, 4] : undefined;
    if (isModel && !firstNode.has(x.model!)) firstNode.set(x.model!, x.node);
    return {
      key: x.key, label: isModel ? `${x.model} · ${x.node}` : x.sensor ? `${x.node} · ${x.sensor === "soc" ? "SoC" : "GPU"}` : x.node,
      color: isModel ? colorOf(modelNames, x.model!) : colorOf(nodeNames, x.node),
      scale: t.scale, fmt: t.fmt, dash: x.sensor === "soc" ? [6, 4] : dash,
    };
  });
  if (t.total && series.length > 1) series.push({ key: "_total", label: t.total, color: C.dim, scale: t.scale, fmt: t.fmt, dash: [4, 4] });
  const memMax = tab === "mem" ? Math.max(0, ...nodes.map((n) => n.telemetry?.memory_total ?? 0)) / GiB : 0;
  const thresholds: Threshold[] = tab === "temp"
    ? [{ value: th.tempCrit, color: C.bad, label: `GPU critical ${th.tempCrit}°` }, { value: th.socCrit, color: C.bad, label: `SoC critical ${th.socCrit}°` }]
    : [];
  return (
    <div className="panel">
      <h2>{tr("Нагрузка кластера")} <span className="hint">{tab === "tps" ? tr("по моделям и узлам") : tr("по узлам")}{tr("; Prometheus, шаг")} {stepFor(ms)} {tr("с")}</span></h2>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <div className="tabs">
          {TABS.map((x) => <button key={x.key} className={tab === x.key ? "on" : ""} onClick={() => setTab(x.key)}>{x.label}</button>)}
        </div>
        <WindowTabs value={win} onChange={setWin} />
      </div>
      {err ? <div className="no-chart">{historyErr(err)}</div>
        : cur && series.length === 0 ? <div className="no-chart">{tab === "tps" ? tr("Генерации за это окно не было.") : tr("Нет данных за это окно.")}</div>
        : <Chart data={cur?.buckets ?? []} series={series} yMin={0} yMax={t.yMax ?? (memMax || undefined)} thresholds={thresholds}
            spanMs={ms} height={220} />}
    </div>
  );
}

function ModelRow({ m, nodeName, th, onAuthLost }: { m: Model; nodeName: string; th: Th; onAuthLost: () => void }) {
  const load = useCallback(() => api.metrics(m.id), [m.id]);
  const { data: mm } = usePoll<ModelMetrics>(load, 10000, onAuthLost);
  const ttftCls = mm?.ttft_p95_ms !== undefined && th.ttftWarn !== undefined && mm.ttft_p95_ms > th.ttftWarn ? "warn" : "";
  const cacheCls = mm?.cache_hit_rate !== undefined && th.cacheWarn !== undefined && mm.cache_hit_rate < th.cacheWarn ? "warn" : "";
  const p = (v?: number) => (v === undefined ? "—" : `${(v * 100).toFixed(0)} %`);
  return (
    <tr>
      <td>{m.display_name || m.name}{m.aliases?.map((a) => <span key={a} className="tag">{a}</span>)}{m.protected && <span className="tag">{tr("защищена")}</span>}</td>
      <td><span className={`dot ${m.status}`} />{m.status}</td>
      <td>{nodeName}</td>
      <td className="dim">{m.engine}</td>
      <td className={ttftCls}>{mm && mm.ttft_p95_ms === undefined ? <span className="dim">{tr("нет запросов")}</span> : fmt(mm?.ttft_p95_ms, 0, tr(" мс"))}</td>
      <td>{fmt(mm?.tokens_per_sec, 1)}</td>
      <td>{mm ? `${mm.active_requests ?? 0} / ${mm.queue_depth ?? 0}` : "—"}</td>
      <td className={cacheCls}>{p(mm?.cache_hit_rate)}</td>
      <td>{p(mm?.kv_cache_usage)}</td>
      <td>{fmtBytes(m.budget_bytes)}</td>
    </tr>
  );
}

export function ClusterPage({ onAuthLost }: { user: User; onAuthLost: () => void }) {
  const { data: c, err } = usePoll(api.cluster, 5000, onAuthLost);
  const { data: nodes } = usePoll(api.nodes, 5000, onAuthLost);
  const { data: models } = usePoll(api.models, 5000, onAuthLost);
  const th = useThresholds(onAuthLost);
  const active = (models ?? []).filter((m) => ["queued", "loading", "serving"].includes(m.status));
  const nodeName = (id?: string) => (id ? nodes?.find((n) => n.id === id)?.name ?? id.slice(0, 8) : "—");
  const ttftCls = c?.ttft_p95_ms !== undefined && th.ttftWarn !== undefined && c.ttft_p95_ms > th.ttftWarn ? "warn" : "";
  const cacheCls = c?.cache_hit_avg !== undefined && th.cacheWarn !== undefined && c.cache_hit_avg < th.cacheWarn ? "warn" : "";
  return (
    <>
      {err && <div className="err">{err}</div>}
      {c && (
        <div className="stats">
          <Stat label={tr("Узлы online")} value={`${c.nodes_online} / ${c.nodes_total}`} cls={c.nodes_online < c.nodes_total ? "warn" : "ok"} />
          <Stat label={tr("Модели")} value={`${c.models_serving ?? 0}`} sub={tr("работают; активных {0}", c.models_active ?? 0)} />
          <Stat label={tr("GPU, среднее")} value={fmt(c.gpu_util_avg, 0, " %")} sub={[c.cpu_util_avg !== undefined ? `CPU ${c.cpu_util_avg.toFixed(0)} %` : "", c.power_w ? tr("{0} Вт", c.power_w.toFixed(0)) : ""].filter(Boolean).join(" · ") || undefined} />
          <Stat label={tr("Память")} value={c.mem_total ? `${((c.mem_used ?? 0) / c.mem_total * 100).toFixed(0)} %` : "—"}
            sub={c.mem_total ? tr("{0} из {1}", fmtBytes(c.mem_used), fmtBytes(c.mem_total)) : undefined} />
          <Stat label={tr("Темп. макс.")} value={fmt(c.temp_max_c, 0, "°C")} cls={socCls(c.temp_max_c, th)} sub={tr("крит. GPU {0}° · SoC {1}°", th.tempCrit, th.socCrit)} />
          <Stat label="TTFT p95" value={c.ttft_p95_ms === undefined && c.models_serving ? tr("нет запросов") : fmt(c.ttft_p95_ms, 0, tr(" мс"))} cls={ttftCls} sub={th.ttftWarn ? tr("порог {0} мс; среднее по моделям", th.ttftWarn) : tr("среднее по моделям")} />
          <Stat label="Prefix-cache" value={c.cache_hit_avg === undefined ? "—" : `${(c.cache_hit_avg * 100).toFixed(0)} %`} cls={cacheCls}
            sub={th.cacheWarn !== undefined ? tr("порог {0} %", (th.cacheWarn * 100).toFixed(0)) : undefined} />
          <Stat label={tr("Генерация")} value={fmt(c.tokens_per_sec, 1)} sub={tr("ток/с по всем моделям")} />
          <Stat label={tr("Алерты")} value={`${c.alerts_active ?? 0}`} cls={c.alerts_active ? "bad" : ""} sub={tr("активных")} />
        </div>
      )}

      <h2>{tr("Узлы")} <span className="hint">{tr("live-телеметрия агента, обновление 5 с")}</span></h2>
      <div className="nodes">
        {nodes?.map((n) => <NodeCard key={n.id} n={n} models={models ?? []} th={th} onAuthLost={onAuthLost} />)}
        {nodes?.length === 0 && <div className="dim">{tr("Узлов нет.")}</div>}
      </div>

      <div style={{ height: 16 }} />
      <LoadChart th={th} nodes={nodes ?? []} models={models ?? []} onAuthLost={onAuthLost} />

      <div className="panel">
        <h2>{tr("Активные модели")} <span className="hint">{tr("метрики vLLM/llama.cpp, обновление 10 с")}</span></h2>
        <div className="tablewrap"><table>
          <thead><tr><th>{tr("Модель")}</th><th>{tr("Статус")}</th><th>{tr("Узел")}</th><th>{tr("Движок")}</th><th>TTFT p95</th><th>{tr("ток/с")}</th><th>{tr("в работе / очередь")}</th><th>Prefix-cache</th><th>KV</th><th>{tr("Бюджет")}</th></tr></thead>
          <tbody>
            {active.length === 0 && <tr><td colSpan={10} className="dim">{tr("Активных моделей нет.")}</td></tr>}
            {active.map((m) => <ModelRow key={m.id} m={m} nodeName={nodeName(m.node_ids?.[0])} th={th} onAuthLost={onAuthLost} />)}
          </tbody>
        </table></div>
      </div>
    </>
  );
}
