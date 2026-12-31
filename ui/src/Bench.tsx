// Бенчмарк: запуск набора тестов против работающей модели, сравнение моделей по последним
// прогонам, история модели с регрессиями. Защищённые модели (их используют клиенты шлюза, например Flowboard) по
// умолчанию не нагружаем: для них — живые показатели реального трафика, прогон — только явным подтверждением.
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, atLeast, fmtAgo, type BenchHistory, type BenchRun, type Model, type User } from "./api";
import { errText } from "./ModelForm";
import { Metrics } from "./Models";
import { usePoll } from "./usePoll";
import { locale, tr } from "./i18n";

const TESTS: Record<string, [string, string]> = {
  decode: [tr("Скорость генерации"), tr("код и проза при разной температуре, принятие черновика (спекулятивное декодирование)")],
  prefill: ["Prefill", tr("длинный промпт ~40k токенов: скорость prefill и время до первого токена")],
  stall: [tr("Подвисание"), tr("насколько замирает генерация, пока рядом идёт длинный prefill")],
  conc: [tr("Параллельные потоки"), tr("суммарная скорость при N одновременных запросах")],
  curve: [tr("Кривая нагрузки"), tr("1, 2, 4, 8 одновременных запросов: время до первого токена, ITL, суммарная скорость")],
  needle: [tr("Иголка"), tr("найти фразу в документе на 90% контекста модели")],
  tools: [tr("Вызовы функций"), tr("40 просьб с инструментами — выбран нужный, аргументы верны")],
  complex: [tr("Код: брони комнат"), tr("решение модели проверяется нашими скрытыми тестами в изолированном контейнере без сети")],
  hardcore: [tr("Код: таблица с формулами"), tr("то же на большой задаче — десятки минут")],
  sanity: [tr("Связность"), tr("длинный текст без зацикливания и пустых ответов")],
  gsm8k: ["GSM8K", tr("250 школьных задач по математике — точный ответ (~10–20 мин)")],
  mmlu_pro: ["MMLU-Pro", tr("500 вопросов с 10 вариантами по 14 областям знаний (~15–30 мин)")],
  ifeval: ["IFEval", tr("следование проверяемым инструкциям формата: без запятых, N слов, JSON… (~10 мин)")],
};
// метрика → [подпись, единица, больше — лучше]; совпадает с cp/dgx_cp/bench/trends.py
const METRICS: [string, string, string, boolean, string][] = [
  ["decode_code", tr("Генерация, код"), tr("ток/с"), true, tr("Код")],
  ["decode_prose", tr("Генерация, проза"), tr("ток/с"), true, tr("Проза")],
  ["decode_complex", tr("Генерация, сложный код"), tr("ток/с"), true, tr("Сложный код")],
  ["accept_len", tr("Токенов за шаг с черновиком"), tr("ток"), true, tr("Черновик")],
  ["conc_total", tr("Параллельно, сумма"), tr("ток/с"), true, tr("Параллельно")],
  ["prefill_tps", "Prefill", tr("ток/с"), true, "Prefill"],
  ["ttft_s", tr("Первый токен (длинный промпт)"), tr("с"), false, "TTFT"],
  ["stall_ms", tr("Худшее подвисание"), tr("мс"), false, tr("Подвисание")],
  ["tools_pct", tr("Вызовы функций"), "%", true, "Tools"],
  ["needle_pct", tr("Иголка найдена"), "%", true, tr("Иголка")],
  ["curve_peak", tr("Пик суммарной скорости на кривой нагрузки"), tr("ток/с"), true, tr("Пик")],
  ["complex_pct", tr("Код: скрытые тесты"), "%", true, tr("Код-тесты")],
  ["gsm8k_pct", tr("GSM8K — математика"), "%", true, "GSM8K"],
  ["mmlu_pro_pct", tr("MMLU-Pro — знания"), "%", true, "MMLU-Pro"],
  ["ifeval_pct", tr("IFEval — следование инструкциям"), "%", true, "IFEval"],
];
// версия набора тестов (trends.SUITE): цифры прежних версий с новыми не сравниваются, кроме открытых наборов
const SUITE = 2;
const DATASETS = new Set(["gsm8k_pct", "mmlu_pro_pct", "ifeval_pct"]);
const oldSuite = (r: BenchRun) => Number(r.context.suite ?? 1) < SUITE;
const OldSuite = () => <span className="dim small" title={tr("задания были другими — с новыми прогонами сравнимы только GSM8K, MMLU-Pro и IFEval")}>{tr("прежний набор тестов")}</span>;
const LABEL = Object.fromEntries(METRICS.map(([k, l, u]) => [k, [l, u]]));
const STATUS = { running: tr("идёт"), done: tr("готово"), failed: tr("ошибка"), cancelled: tr("отменён") } as const;

const fmt = (v?: number | null) => (v == null ? "—" : Math.abs(v) >= 1000 ? v.toFixed(0) : v.toFixed(1));
const QUALITY = new Set(["tools_pct", "needle_pct", "complex_pct", "gsm8k_pct", "mmlu_pro_pct", "ifeval_pct"]);
const GROUPS: [string, string[]][] = [[tr("Скорость"), ["decode", "prefill", "stall", "conc", "curve"]],
  [tr("Качество"), ["tools", "needle", "sanity", "complex", "hardcore", "gsm8k", "mmlu_pro", "ifeval"]]];

type CurvePt = { conc: number; ttft_p50_ms: number; ttft_max_ms: number; per_stream_tps: number; itl_ms: number; total_tps: number };

/** Кривая нагрузки: суммарная скорость и скорость одного потока от числа одновременных запросов. */
function Curve({ pts }: { pts: CurvePt[] }) {
  const W = 360, H = 150, P = 30;
  const maxX = Math.max(...pts.map((p) => p.conc)), maxY = Math.max(...pts.map((p) => p.total_tps), 1) * 1.1;
  const x = (c: number) => P + ((Math.log2(c)) / Math.max(Math.log2(maxX), 1)) * (W - 2 * P);
  const y = (v: number) => H - P + 8 - (v / maxY) * (H - P - 10);
  const line = (k: "total_tps" | "per_stream_tps") => pts.map((p, i) => `${i ? "L" : "M"}${x(p.conc)},${y(p[k])}`).join(" ");
  return (
    <div className="row" style={{ alignItems: "flex-start", margin: "8px 0", gap: 18 }}>
      <svg width={W} height={H} viewBox={`0 0 ${W} ${H}`} style={{ background: "var(--panel2)", borderRadius: 8, maxWidth: "100%", height: "auto" }}>
        {pts.map((p) => <text key={p.conc} x={x(p.conc)} y={H - 6} fontSize={10} fill="var(--dim)" textAnchor="middle">{p.conc}</text>)}
        <path d={line("total_tps")} fill="none" stroke="var(--ok)" strokeWidth={2} />
        <path d={line("per_stream_tps")} fill="none" stroke="#7aa2ff" strokeWidth={2} strokeDasharray="4 3" />
        {pts.map((p) => <circle key={p.conc} cx={x(p.conc)} cy={y(p.total_tps)} r={3} fill="var(--ok)"><title>{tr("{0}: {1} ток/с всего", p.conc, p.total_tps)}</title></circle>)}
        <text x={P} y={12} fontSize={10} fill="var(--ok)">{tr("всего, ток/с")}</text>
        <text x={P + 80} y={12} fontSize={10} fill="#7aa2ff">{tr("один поток")}</text>
        <text x={W - 8} y={12} fontSize={10} fill="var(--dim)" textAnchor="end">{tr("по оси X — запросов сразу")}</text>
      </svg>
      <div style={{ overflowX: "auto", maxWidth: "100%" }}><table className="bench-t" style={{ width: "auto" }}>
        <thead><tr><th className="num">{tr("Запросов")}</th><th className="num">{tr("Всего")}<div className="unit">{tr("ток/с")}</div></th><th className="num">{tr("Один поток")}<div className="unit">{tr("ток/с")}</div></th>
          <th className="num">ITL<div className="unit">{tr("мс")}</div></th><th className="num">TTFT p50 / max<div className="unit">{tr("мс")}</div></th></tr></thead>
        <tbody>{pts.map((p) => <tr key={p.conc}><td className="num">{p.conc}</td><td className="num">{fmt(p.total_tps)}</td><td className="num">{fmt(p.per_stream_tps)}</td>
          <td className="num">{fmt(p.itl_ms)}</td><td className="num">{p.ttft_p50_ms} / {p.ttft_max_ms}</td></tr>)}</tbody>
      </table></div>
    </div>
  );
}
type Col = (typeof METRICS)[number];

/** Двухстрочная шапка: группы «Скорость | Качество», под ними короткие подписи и единицы; полное название — в подсказке. */
function Head({ lead, cols }: { lead: string[]; cols: Col[] }) {
  const speed = cols.filter(([k]) => !QUALITY.has(k)).length, qual = cols.length - speed;
  return (
    <thead>
      <tr>
        {lead.map((l) => <th key={l} rowSpan={2}>{l}</th>)}
        {speed > 0 && <th colSpan={speed} className="grp">{tr("Скорость")}</th>}
        {qual > 0 && <th colSpan={qual} className="grp">{tr("Качество")}</th>}
      </tr>
      <tr>{cols.map(([k, l, u, , sh]) => <th key={k} className="num" title={l}>{sh}<div className="unit">{u}</div></th>)}</tr>
    </thead>
  );
}
const ordered = (cols: Col[]) => [...cols.filter(([k]) => !QUALITY.has(k)), ...cols.filter(([k]) => QUALITY.has(k))];
const when = (ms?: number) => (ms ? new Date(ms).toLocaleString(locale(), { dateStyle: "short", timeStyle: "short" }) : "—");
const dur = (r: BenchRun) => {
  if (!r.started_at_ms) return "";
  const s = Math.round(((r.finished_at_ms ?? Date.now()) - r.started_at_ms) / 1000);
  return s < 60 ? tr("{0} с", s) : tr("{0} мин {1} с", Math.floor(s / 60), s % 60);
};

function download(name: string, text: string, type: string) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

export function BenchPage({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  const loadModels = useCallback(() => Promise.all([api.models(), api.benchLatest()]), []);
  const { data } = usePoll(loadModels, 10000, onAuthLost);
  const [models, latest] = data ?? [[], []];
  const [sel, setSel] = useState("");
  const serving = models.filter((m) => m.status === "serving");
  useEffect(() => {
    if (!sel && models.length) setSel((serving.find((m) => !m.protected) ?? serving[0] ?? models[0]).id);
  }, [models, sel, serving]);
  const model = models.find((m) => m.id === sel);

  return (
    <div className="bench">
      <Compare latest={latest} models={models} onPick={setSel} />
      <div className="panel">
        <h2 className="row">
          <span>{tr("Модель")}</span>
          <select value={sel} onChange={(e) => setSel(e.target.value)} style={{ minWidth: 300 }}>
            {models.map((m) => <option key={m.id} value={m.id}>{m.display_name || m.name}{m.display_name && m.display_name !== m.name ? ` · ${m.name}` : ""}{m.status === "serving" ? "" : tr(" (не запущена)")}{m.protected ? " 🛡" : ""}</option>)}
          </select>
        </h2>
        {model?.protected && model.status === "serving" && (
          <div className="small" style={{ marginBottom: 8 }}>
            <b>{tr("🛡 Живые показатели реального трафика")}</b> <span className="dim">{tr("— модель защищена (её используют клиенты шлюза), синтетикой её по умолчанию не нагружаем")}</span>
            <Metrics id={model.id} onAuthLost={onAuthLost} />
          </div>
        )}
        {model && <ModelBench key={model.id} model={model} user={user} onAuthLost={onAuthLost} />}
      </div>
    </div>
  );
}

function Compare({ latest, models, onPick }: { latest: BenchRun[]; models: Model[]; onPick: (id: string) => void }) {
  const cols = ordered(METRICS).filter(([k]) => latest.some((r) => r.metrics[k] != null));
  const best = useMemo(() => Object.fromEntries(cols.map(([k, , , hi]) => {
    const vs = latest.filter((r) => DATASETS.has(k) || !oldSuite(r)).map((r) => r.metrics[k]).filter((v): v is number => typeof v === "number");
    return [k, vs.length > 1 ? (hi ? Math.max(...vs) : Math.min(...vs)) : undefined];
  })), [latest, cols]);
  function csv() {
    const head = ["model", "run", "date", ...cols.map(([k, l, u]) => `${l}${u ? ` (${u})` : ""} [${k}]`)];
    const rows = latest.map((r) => [r.model_name, r.id, new Date(r.started_at_ms ?? 0).toISOString(), ...cols.map(([k]) => r.metrics[k] ?? "")]);
    download("bench-compare.csv", [head, ...rows].map((x) => x.map((c) => `"${String(c).replace(/"/g, '""')}"`).join(",")).join("\n"), "text/csv");
  }
  return (
    <div className="panel">
      <h2 className="row" style={{ justifyContent: "space-between" }}>
        <span>{tr("Сравнение моделей")} <span className="hint">{tr("последний удачный прогон каждой модели")}{latest.length > 1 ? tr("; лучшее значение — зелёным") : ""}</span></span>
        {latest.length > 0 && <button className="btn" onClick={csv}>CSV</button>}
      </h2>
      {!latest.length ? <div className="dim">{tr("Прогонов ещё нет — выберите модель ниже и запустите бенчмарк.")}</div> : (
        <div style={{ overflowX: "auto" }}>
          <table className="bench-t">
            <Head lead={[tr("Модель")]} cols={cols} />
            <tbody>
              {latest.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap"><a href="#" className="link" title={tr("выбрать модель ниже")} onClick={(e) => { e.preventDefault(); onPick(r.model_id); }}><b>{models.find((m) => m.id === r.model_id)?.display_name || r.model_name}</b></a>
                    <div className="dim small">{[models.find((m) => m.id === r.model_id)?.display_name ? r.model_name : null, when(r.started_at_ms)].filter(Boolean).join(" · ")}</div>
                    <div className="dim small">{[r.context.quantization, r.context.kv_cache_dtype && `KV ${r.context.kv_cache_dtype}`, r.context.draft_method].filter(Boolean).join(" · ")}</div>
                    {oldSuite(r) && <OldSuite />}</td>
                  {cols.map(([k]) => {
                    const from = r.metric_runs?.[k];
                    return <td key={k} className={"num" + (r.metrics[k] != null && r.metrics[k] === best[k] && (DATASETS.has(k) || !oldSuite(r)) ? " ok" : "")}
                      title={from ? tr("из более раннего прогона {0}", when(from.started_at_ms)) : undefined}>
                      {fmt(r.metrics[k])}{from ? <sup className="dim">*</sup> : null}</td>;
                  })}
                </tr>
              ))}
            </tbody>
          </table>
          {latest.some((r) => r.metric_runs) && <div className="dim small">{tr("* — из более раннего удачного прогона этой модели (наведите — дата)")}</div>}
        </div>
      )}
    </div>
  );
}

function ModelBench({ model, user, onAuthLost }: { model: Model; user: User; onAuthLost: () => void }) {
  const load = useCallback(() => api.benchHistory(model.id), [model.id]);
  const { data: h, err, refresh } = usePoll<BenchHistory>(load, 3000, onAuthLost);
  const operator = atLeast(user, "operator");
  const [tests, setTests] = useState<string[] | null>(null);
  const [conc, setConc] = useState("");
  const [force, setForce] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [actionErr, setActionErr] = useState("");
  const [open, setOpen] = useState<string>("");
  const prot = !!h?.protected;
  const chosen = (tests ?? h?.default_tests ?? []).filter((t) => !(prot && h?.load_tests.includes(t)));
  const active = h?.active;
  const mine = active?.model_id === model.id ? active : null;
  const hcols = ordered(METRICS).filter(([k]) => h?.runs.some((r) => r.metrics[k] != null));

  async function start() {
    setActionErr("");
    try {
      const r = await api.benchStart(model.id, { tests: chosen, conc: conc ? Number(conc) : undefined, force: force && !prot, confirm_protected: prot && confirm });
      setOpen(r.id); refresh();
    } catch (e) { setActionErr(errText(e)); }
  }
  async function cancel(id: string) {
    setActionErr("");
    try { await api.benchCancel(id); refresh(); } catch (e) { setActionErr(errText(e)); }
  }
  const toggle = (t: string) => setTests((cur) => {
    const base = cur ?? h?.default_tests ?? [];
    return base.includes(t) ? base.filter((x) => x !== t) : [...base, t];
  });

  return (
    <>
      {err && <div className="err">{err}</div>}
      {operator && h && (
        <div style={{ marginBottom: 14 }}>
          <h3 style={{ margin: "6px 0" }}>{tr("Запуск")}</h3>
          {prot && (
            <div className="warn small" style={{ marginBottom: 8 }}>
              {tr("Модель защищена — её используют клиенты шлюза (Flowboard). Прогон возможен только в тишине (5 минут без запросов), без нагрузочных и долгих тестов, и")} <b>{tr("прерывается сам при первом запросе клиента")}</b>.
            </div>
          )}
          {GROUPS.map(([g, ts]) => (
            <div key={g}>
              <div className="grp-title">{g}</div>
              <div className="grid">
                {ts.filter((t) => h.tests.includes(t)).map((t) => {
                  const [label, hint] = TESTS[t];
                  const off = prot && h.load_tests.includes(t);
                  return (
                    <div key={t} className="test">
                      <label className="check" title={off ? tr("на защищённой модели — нельзя") : hint}>
                        <input type="checkbox" disabled={off} checked={chosen.includes(t)} onChange={() => toggle(t)} />
                        <span>{label}<div className="dim small">{off ? tr("нельзя на защищённой модели") : hint}</div></span>
                      </label>
                      {t === "conc" && !off && chosen.includes(t) && <label className="small dim conc">{tr("потоков")}
                        <input value={conc} onChange={(e) => setConc(e.target.value.replace(/\D/g, ""))} placeholder={String(model.n_parallel ?? 2)} /></label>}
                    </div>
                  );
                })}
              </div>
            </div>
          ))}
          <div className="row">
            {!prot && <label className="small dim" title={tr("обычно прогон отказывается стартовать, если у какой-либо модели идут запросы — цифры были бы искажены")}>
              <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} /> {tr("не ждать простоя")}</label>}
            {prot && <label className="small"><input type="checkbox" checked={confirm} onChange={(e) => setConfirm(e.target.checked)} /> {tr("понимаю, запустить на защищённой модели")}</label>}
            <button className="btn primary" disabled={!chosen.length || !!active || model.status !== "serving" || (prot && !confirm)} onClick={start}>{tr("Запустить")}</button>
            {model.status !== "serving" && <span className="dim small">{tr("модель не запущена")}</span>}
            {active && !mine && <span className="warn small">{tr("идёт бенчмарк")} {active.model_name} {tr("— одновременно только один")}</span>}
          </div>
          <div className="dim small" style={{ marginTop: 6 }}>{tr("Бенчмарк нагружает GPU. Первый тест кода скачает образ python:3.12-slim для песочницы, первый набор на качество — датасет с Hugging Face (дальше — из кэша, без сети).")}</div>
          {actionErr && <div className="err small">{actionErr}</div>}
        </div>
      )}

      {mine && <RunView id={mine.id} live onCancel={operator ? () => cancel(mine.id) : undefined} onAuthLost={onAuthLost} />}

      {h && h.regressions.length > 0 && (
        <div className="bad small" style={{ margin: "8px 0" }}>
          <b>{tr("Регрессия в последнем прогоне")}</b> {tr("(относительно медианы до 5 предыдущих):")}
          {h.regressions.map((g) => (
            <div key={g.metric}>• {LABEL[g.metric]?.[0] ?? g.label}: {fmt(g.now)} {LABEL[g.metric]?.[1] ?? g.unit} {tr("при обычных")} {fmt(g.usual)} ({g.change > 0 ? "+" : ""}{g.change}{g.points ? tr(" п.п.") : "%"})
              {g.since.length > 0 && <span className="dim"> {tr("— изменилось:")} {g.since.join("; ")}</span>}</div>
          ))}
        </div>
      )}

      <h3 style={{ margin: "10px 0 6px" }}>{tr("История")}</h3>
      {!h?.runs.length ? <div className="dim small">{tr("Прогонов этой модели ещё не было.")}</div> : (
        <div style={{ overflowX: "auto" }}>
          <table className="bench-t">
            <Head lead={[tr("Когда"), tr("Статус")]} cols={hcols} />
            <tbody>
              {h.runs.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap"><a href="#" className="link" title={tr("лог и контекст прогона")} onClick={(e) => { e.preventDefault(); setOpen(open === r.id ? "" : r.id); }}>{when(r.started_at_ms)} {open === r.id ? "▾" : "▸"}</a>
                    <div className="dim small">{dur(r)} · {r.created_by}</div>{r.status === "done" && oldSuite(r) && <OldSuite />}</td>
                  <td className={r.status === "done" ? "ok" : r.status === "failed" ? "bad" : "dim"} title={r.error}>{STATUS[r.status]}
                    <div className="small dim" title={r.tests.map((t) => TESTS[t]?.[0] ?? t).join(", ")}>{r.tests.length === h.default_tests.length && h.default_tests.every((t) => r.tests.includes(t)) ? tr("стандартный набор") : r.tests.length <= 2 ? r.tests.map((t) => TESTS[t]?.[0] ?? t).join(", ") : tr("{0} тестов", r.tests.length)}</div>
                    {r.error && <div className="small dim err-line">{r.error.length > 60 ? r.error.slice(0, 58) + "…" : r.error}</div>}</td>
                  {hcols.map(([k]) => <td key={k} className="num">{fmt(r.metrics[k])}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open && open !== mine?.id && <RunView key={open} id={open} onAuthLost={onAuthLost} />}
    </>
  );
}

function RunView({ id, live, onCancel, onAuthLost }: { id: string; live?: boolean; onCancel?: () => void; onAuthLost: () => void }) {
  const load = useCallback(() => api.benchRun(id), [id]);
  const { data: r } = usePoll(load, live ? 2000 : 600000, onAuthLost);
  if (!r) return null;
  const mmluCats = (r.result?.mmlu_pro as { by_category?: Record<string, number> } | undefined)?.by_category;
  // тест не уложился (контекст на запрос меньше теста) или упал — показать причину, а не просто пустую колонку
  const notRun = Object.entries(r.result ?? {}).flatMap(([t, v]) => {
    const o = v as { skipped?: string; error?: string } | null;
    return o && typeof o === "object" && !Array.isArray(o) && (o.skipped || o.error) ? [[t, o.skipped ?? tr("ошибка: {0}", o.error)] as [string, string]] : [];
  });
  const ctx = Object.entries(r.context).filter(([k]) => k !== "sampling").map(([k, v]) => `${k}: ${typeof v === "object" ? JSON.stringify(v) : v}`);
  return (
    <div style={{ margin: "10px 0" }}>
      <div className="row small">
        <b>{r.status === "running" ? tr("Идёт прогон") : tr("Прогон")} {r.id}</b>
        <span className="dim">{dur(r)}</span>
        {r.status === "running" && onCancel && <button className="btn danger" onClick={onCancel}>{tr("Отменить")}</button>}
        {r.result && <button className="btn" onClick={() => download(`${r.id}.json`, JSON.stringify(r, null, 1), "application/json")}>JSON</button>}
      </div>
      <div className="dim small" style={{ margin: "4px 0" }}>{tr("тесты:")} {r.tests.map((t) => TESTS[t]?.[0] ?? t).join(", ")}{ctx.length > 0 && <> · {ctx.join(" · ")}</>}</div>
      {r.error && <div className="err small">{r.error}</div>}
      {notRun.length > 0 && <div className="dim small" style={{ margin: "4px 0" }}>{notRun.map(([t, why]) => <div key={t}>{TESTS[t]?.[0] ?? t}: {why}</div>)}</div>}
      {Array.isArray(r.result?.curve) && (r.result.curve as CurvePt[]).length > 0 && <Curve pts={r.result.curve as CurvePt[]} />}
      {mmluCats && <div className="dim small" style={{ margin: "4px 0" }}>{tr("MMLU-Pro по областям:")} {Object.entries(mmluCats).map(([k, v]) => `${k} ${v}%`).join(" · ")}</div>}
      <pre className="logs" style={{ maxHeight: 320 }}>{r.log || (r.status === "running" ? tr("запуск…") : tr("лога нет"))}</pre>
      {!live && r.finished_at_ms && <div className="dim small">{tr("завершён")} {fmtAgo(r.finished_at_ms)}</div>}
    </div>
  );
}
