import { forwardRef, useCallback, useEffect, useImperativeHandle, useRef, useState, type ReactNode } from "react";
import { api, atLeast, REASONING, type ChatMsg, type ChatTool, type Model, type User } from "./api";
import { errText } from "./ModelForm";
import { Markdown } from "./Markdown";
import { usePoll } from "./usePoll";
import { locale, tr } from "./i18n";

const KEY = "dgx.chat.model";

/** Страница «Чат»: выбор запущенной модели и тестовый диалог с ней; режим «Сравнить» — один вопрос двум моделям
 *  (или одной модели напрямую и через шлюз), ответы рядом со скоростью и токенами. */
export function ChatPage({ user, onAuthLost, modelId, onModel }: {
  user: User; onAuthLost: () => void; modelId?: string; onModel: (id: string) => void;
}) {
  const load = useCallback(() => api.models(), []);
  const { data: models, err } = usePoll(load, 5000, onAuthLost);
  const loadGw = useCallback(() => api.gatewayModels(), []);
  const { data: gw } = usePoll(loadGw, 15000, onAuthLost);
  const serving = (models ?? []).filter((x) => x.status === "serving");
  let saved = "";
  try { saved = localStorage.getItem(KEY) ?? ""; } catch { /* нет хранилища */ }
  const id = modelId ?? saved;
  const m = serving.find((x) => x.id === id) ?? serving[0];
  const pick = (v: string) => { try { localStorage.setItem(KEY, v); } catch { /* нет хранилища */ } onModel(v); };
  const [compare, setCompare] = useState(false);
  const [id2, setId2] = useState<string>();
  const m2 = serving.find((x) => x.id === id2) ?? serving.find((x) => x.id !== m?.id) ?? m;
  const [web, setWebState] = useState(() => { try { return localStorage.getItem("dgx.chat.web") === "1"; } catch { return false; } });
  const setWeb = (v: boolean) => { setWebState(v); try { localStorage.setItem("dgx.chat.web", v ? "1" : "0"); } catch { /* нет хранилища */ } };
  const [text, setText] = useState("");
  const [busyN, setBusyN] = useState(0);
  const a = useRef<ChatHandle>(null), b = useRef<ChatHandle>(null);
  const onBusy = useCallback((on: boolean) => setBusyN((n) => Math.max(0, n + (on ? 1 : -1))), []);
  const pub = (x?: Model) => gw?.find((g) => x && g.model_id === x.id && g.published)?.name;
  const busy = busyN > 0;
  function send() {
    const q = text.trim();
    if (!q || busy) return;
    setText("");
    a.current?.send(q);
    if (compare) b.current?.send(q);
  }
  if (!atLeast(user, "operator")) return <div className="panel dim">{tr("Тестовый чат доступен операторам.")}</div>;
  return (
    <div className="panel">
      <h2 className="row" style={{ justifyContent: "space-between" }}>
        <span>{tr("Чат")} <span className="hint">{tr("проверка запущенной модели — напрямую в движок или через шлюз, как внешние клиенты; история только в браузере")}</span></span>
        {serving.length > 0 && <span className="row">
          <button className={`btn${compare ? " on-toggle" : ""}`} aria-pressed={compare} disabled={busy}
            title={tr("Один вопрос — два ответа рядом: две модели или одна напрямую и через шлюз")} onClick={() => setCompare(!compare)}>{tr("⇄ Сравнить")}</button>
          {!compare && <ModelSelect models={serving} value={m?.id} onChange={pick} />}
        </span>}
      </h2>
      {err && <div className="err small">{err}</div>}
      {models && !serving.length && <div className="dim">{tr("Нет запущенных моделей — запустите модель на странице «Модели».")}</div>}
      {m && <div className={compare ? "chat-compare" : ""}>
        <Chat ref={a} m={m} published={pub(m)} web={web} onBusy={onBusy}
          header={compare ? <ModelSelect models={serving} value={m.id} onChange={pick} /> : undefined} />
        {compare && m2 && <Chat ref={b} m={m2} published={pub(m2)} web={web} onBusy={onBusy}
          header={<ModelSelect models={serving} value={m2.id} onChange={setId2} />} />}
      </div>}
      {m && <div className="row chat" style={{ marginTop: 6, alignItems: "flex-end" }}>
        <textarea rows={3} style={{ flex: 1 }} placeholder={compare ? tr("Вопрос обеим… (Enter — отправить, Shift+Enter — новая строка)") : tr("Сообщение… (Enter — отправить, Shift+Enter — новая строка)")} value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } }} />
        <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
          <button className={`btn web-toggle${web ? " on" : ""}`} aria-pressed={web} onClick={() => setWeb(!web)}
            title={tr("Поиск в интернете: модель сможет искать, поиск выполняет сервер через свой SearXNG на Spark; открывать ссылки модель не может. Запросы, которые составит модель, уходят в публичные поисковики. Нужна модель с вызовом инструментов.")}>
            {tr("🌐 Поиск")} {web ? tr("вкл") : tr("выкл")}</button>
          {busy ? <button className="btn" onClick={() => { a.current?.stop(); b.current?.stop(); }}>{tr("Стоп")}</button>
            : <button className="btn primary" disabled={!text.trim()} onClick={send}>{tr("Отправить")}</button>}
          <button className="btn" disabled={busy} title={tr("очистить историю диалога")} onClick={() => { a.current?.clear(); b.current?.clear(); }}>{tr("Новый чат")}</button>
          <button className="btn" title={tr("скачать диалог в Markdown")} onClick={() => {
            const md = [a.current?.markdown(), compare ? b.current?.markdown() : ""].filter(Boolean).join("\n\n---\n\n");
            const el = document.createElement("a");
            el.href = URL.createObjectURL(new Blob([md], { type: "text/markdown" }));
            el.download = `chat-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, "-")}.md`;
            el.click();
            setTimeout(() => URL.revokeObjectURL(el.href), 1000);
          }}>⬇ Markdown</button>
        </div>
      </div>}
    </div>
  );
}

function ModelSelect({ models, value, onChange }: { models: Model[]; value?: string; onChange: (id: string) => void }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}>
      {models.map((x) => <option key={x.id} value={x.id}>{x.name}{x.aliases?.length ? ` (${x.aliases.join(", ")})` : ""}</option>)}
    </select>
  );
}

/** Модели с рассуждениями (--reasoning-parser): рассуждения входят в max_tokens, 1024 обрезает их на полпути. */
function defaultMaxTokens(m: Model): number {
  if (!(m.extra_args ?? []).some((a) => a.startsWith("--reasoning-parser"))) return 1024;
  const ctx = m.context_length ?? 0;
  return ctx > 8192 ? Math.min(32768, ctx - 4096) : 8192;
}

type ChatHandle = { send: (q: string) => void; stop: () => void; clear: () => void; markdown: () => string };

type Turn = ChatMsg & { tools?: ChatTool[]; model?: string; reasoning?: string; stats?: string; error?: string; promptTokens?: number };

const host = (u: string) => { try { return new URL(u).hostname.replace(/^www\./, ""); } catch { return u; } };

/** Тестовый чат (история сохраняется при смене модели — удобно сравнивать): запрос прямо в движок модели (мимо шлюза), ответ потоком; TTFT и скорость считаются в браузере. */
const Chat = forwardRef<ChatHandle, { m: Model; published?: string; web: boolean; onBusy: (on: boolean) => void; header?: ReactNode }>(
  function Chat({ m, published, web, onBusy, header }, ref) {
  const [via, setVia] = useState<"engine" | "gateway">("engine");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [system, setSystem] = useState("");
  const [maxTokens, setMaxTokens] = useState(() => defaultMaxTokens(m));
  const [temp, setTemp] = useState("");
  const [topP, setTopP] = useState("");
  const [topK, setTopK] = useState("");
  const [reasoning, setReasoning] = useState("");
  const [busy, setBusyState] = useState(false);
  const setBusy = (v: boolean) => { setBusyState(v); onBusy(v); };
  const [showReason, setShowReason] = useState(true);
  const abort = useRef<AbortController | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => { if (box.current) box.current.scrollTop = box.current.scrollHeight; }, [turns]);
  useEffect(() => () => abort.current?.abort(), []);
  useEffect(() => { if (!published) setVia("engine"); }, [published]);
  useEffect(() => { setMaxTokens(defaultMaxTokens(m)); }, [m.id]); // eslint-disable-line react-hooks/exhaustive-deps

  useImperativeHandle(ref, () => ({ send, stop: () => abort.current?.abort(), clear: () => setTurns([]), markdown }));
  const [copied, setCopied] = useState(-1);
  const lastPrompt = [...turns].reverse().find((t) => t.promptTokens)?.promptTokens;
  const ctxLen = m.context_length;

  function markdown(): string {
    const head = tr("# Чат с {0}\n\n{1}{2}\n", m.display_name || m.name, new Date().toLocaleString(locale()), system.trim() ? tr("\n\n**Системный промпт:** {0}", system.trim()) : "");
    return head + turns.map((t) => t.role === "user" ? tr("\n## Вопрос\n\n{0}\n", t.content)
      : tr("\n## Ответ{0}\n\n{1}{2}{3}\n", t.model ? ` (${t.model})` : "", t.content, t.tools?.length ? tr("\n\nИсточники:\n") + t.tools.flatMap((x) => x.results ?? []).map((r) => `- [${r.title || r.url}](${r.url})`).join("\n") : "", t.stats ? `\n\n_${t.stats}_` : "")).join("");
  }
  async function copy(i: number, text: string) {
    try { await navigator.clipboard.writeText(text); setCopied(i); setTimeout(() => setCopied(-1), 1500); } catch { /* нет доступа к буферу (не https) */ }
  }
  function retry() {
    const i = turns.map((t) => t.role).lastIndexOf("user");
    if (i < 0 || busy) return;
    void send(turns[i].content, turns.slice(0, i));
  }

  async function send(q: string, base: Turn[] = turns) {
    if (!q || busy) return;
    const history: ChatMsg[] = [...(system.trim() ? [{ role: "system" as const, content: system.trim() }] : []),
      ...base.filter((t) => !t.error).map(({ role, content }) => ({ role, content })), { role: "user", content: q }];
    setTurns([...base, { role: "user", content: q }, { role: "assistant", content: "", model: via === "gateway" ? tr("{0} через шлюз", published) : tr("{0} напрямую", m.name) }]);
    setBusy(true);
    const ac = new AbortController();
    abort.current = ac;
    const t0 = performance.now();
    let first = 0, chunks = 0, tokens = 0, prompt = 0;
    const patch = (f: (t: Turn) => Turn) => setTurns((ts) => [...ts.slice(0, -1), f(ts[ts.length - 1])]);
    const stats = () => {
      const total = (performance.now() - t0) / 1000;
      const n = tokens || chunks;
      const gen = first ? total - (first - t0) / 1000 : 0;
      return [first ? tr("TTFT {0} с", ((first - t0) / 1000).toFixed(2)) : "", prompt ? tr("вход {0} ток.", prompt) : "", tr("выход {0} ток.{1}", n, tokens ? "" : tr(" (≈ фрагментов)")),
        gen > 0 && n > 1 ? tr("{0} ток/с", (n / gen).toFixed(1)) : "", tr("всего {0} с", total.toFixed(1))].filter(Boolean).join(" · ");
    };
    try {
      await api.chat(m.id, { messages: history, max_tokens: maxTokens, via, web_search: web,
        ...(temp !== "" ? { temperature: Number(temp) } : {}), ...(topP !== "" ? { top_p: Number(topP) } : {}),
        ...(topK !== "" ? { top_k: Number(topK) } : {}), ...(reasoning ? { reasoning } : {}) }, (d) => {
        if (d.usage) { tokens = d.usage.completion_tokens ?? 0; prompt = d.usage.prompt_tokens ?? 0; return; }
        if (d.tool) { const tool = d.tool; patch((t) => ({ ...t, tools: [...(t.tools ?? []), tool] })); return; }
        if (!first) first = performance.now();
        chunks++;
        patch((t) => ({ ...t, content: t.content + (d.content ?? ""), reasoning: d.reasoning ? (t.reasoning ?? "") + d.reasoning : t.reasoning }));
      }, ac.signal);
      const cut = tokens >= maxTokens;
      patch((t) => ({ ...t, stats: stats() + (!cut ? "" : t.content.trim()
        ? tr(" · обрезано по max_tokens") : tr(" · обрезано во время рассуждений — увеличьте max_tokens")), promptTokens: prompt + tokens || undefined }));
    } catch (e) {
      const stopped = ac.signal.aborted;
      patch((t) => ({ ...t, stats: stopped ? tr("остановлено · {0}", stats()) : undefined, error: stopped ? undefined : errText(e) }));
    } finally {
      setBusy(false);
      abort.current = null;
    }
  }

  return (
    <div className="chat">
      {header && <div style={{ marginBottom: 6 }}>{header}</div>}
      <div className="row small" style={{ marginBottom: 6 }}>
        <input style={{ flex: 1, minWidth: 220 }} placeholder={tr("системный промпт (необязательно)")} value={system} onChange={(e) => setSystem(e.target.value)} />
        <select value={via} onChange={(e) => setVia(e.target.value as "engine" | "gateway")} title={tr("маршрут запроса")}>
          <option value="engine">{tr("напрямую в движок")}</option>
          <option value="gateway" disabled={!published}>{tr("через шлюз")}{published ? ` (${published})` : tr(" — не опубликована")}</option>
        </select>
        <span className="dim">max_tokens</span>
        <input type="number" style={{ width: 80 }} min={1} max={32768} value={maxTokens} onChange={(e) => setMaxTokens(Number(e.target.value) || 1)} />
        <span className="dim">temperature</span>
        <input type="number" style={{ width: 70 }} min={0} max={2} step={0.1} placeholder={String(m.sampling?.temperature ?? tr("авто"))} value={temp} onChange={(e) => setTemp(e.target.value)} />
        <span className="dim">top_p</span>
        <input type="number" style={{ width: 70 }} min={0.01} max={1} step={0.05} placeholder={String(m.sampling?.top_p ?? tr("авто"))} value={topP} onChange={(e) => setTopP(e.target.value)} />
        <span className="dim">top_k</span>
        <input type="number" style={{ width: 70 }} min={-1} max={1000} step={1} placeholder={String(m.sampling?.top_k ?? tr("авто"))} value={topK} onChange={(e) => setTopK(e.target.value)} />
        <select value={reasoning} onChange={(e) => setReasoning(e.target.value)}
          title={tr("Передаётся в шаблон модели: «вкл/выкл» — enable_thinking (Qwen3-подобные, напр. Ornith-1.5-35B), уровни — reasoning_effort (напр. ornith-gate). Что шаблон не знает, он игнорирует.")}>
          <option value="">{tr("рассуждения:")} {m.sampling?.reasoning ? tr("по умолчанию ({0})", m.sampling.reasoning) : tr("как у модели")}</option>
          {REASONING.map(([v, l]) => <option key={v} value={v}>{tr("рассуждения:")} {l}</option>)}
        </select>
        <label className="check"><input type="checkbox" checked={showReason} onChange={(e) => setShowReason(e.target.checked)} /> {tr("показывать рассуждения")}</label>
        {lastPrompt && ctxLen ? <span className={`ctx-ind${lastPrompt / ctxLen > 0.8 ? " warn" : ""}`} title={tr("сколько контекста модели занимает диалог (по последнему ответу: вход + выход)")}>
          {tr("контекст")} {lastPrompt.toLocaleString(locale())} / {ctxLen.toLocaleString(locale())} ({Math.max(1, Math.round(100 * lastPrompt / ctxLen))}%)
          <i style={{ width: `${Math.min(100, 100 * lastPrompt / ctxLen)}%` }} /></span> : null}
      </div>
      <div className="chat-log" ref={box}>
        {!turns.length && (via === "engine"
          ? <div className="dim small">{tr("Запрос идёт прямо в движок модели")} <code>{m.name}</code> {tr("на порту")} {m.serving_port}{tr(", мимо шлюза: внешние клиенты и ключи шлюза не затрагиваются, в журнал запросов не попадает.")}</div>
          : <div className="dim small">{tr("Запрос идёт через шлюз :4000 по имени")} <code>{published}</code> {tr("— так же, как ходят внешние клиенты (ключ шлюза остаётся на сервере). Попадает в журнал запросов и метрики шлюза.")}</div>)}
        {turns.map((t, i) => (
          <div key={i} className={`msg ${t.role}`}>
            {t.role === "assistant" && t.model && <div className="dim small">{t.model}</div>}
            {t.tools?.map((tl, k) => (
              <details key={k} className="tool small" open>
                <summary>🔎 «{tl.query}» — {tl.error ? <span className="err">{tl.error}</span> : tr("{0} результатов", tl.results?.length ?? 0)}</summary>
                <div className="src-cards">{tl.results?.map((r) => (
                  <a key={r.url} className="src-card" href={r.url} target="_blank" rel="noopener noreferrer nofollow" title={r.snippet}>
                    <b>{r.title || r.url}</b><span className="dim">{host(r.url)}</span>
                  </a>))}</div>
              </details>
            ))}
            {t.reasoning && showReason && <div className="reason">{t.reasoning}</div>}
            <div className="body">{t.content ? (t.role === "assistant" ? <Markdown text={t.content} /> : t.content)
              : (busy && i === turns.length - 1 ? <span className="dim">…</span> : "")}</div>
            {t.error && <div className="err small">{t.error}</div>}
            {t.role === "assistant" && (t.stats || t.error) && (
              <div className="msg-actions small">
                {t.stats && <span className="dim">{t.stats}</span>}
                {t.content && <button className="link-btn" title={tr("копировать ответ (Markdown)")} onClick={() => copy(i, t.content)}>{copied === i ? tr("✓ скопировано") : tr("⧉ копировать")}</button>}
                {i === turns.length - 1 && !busy && <button className="link-btn" title={tr("спросить ещё раз тот же вопрос")} onClick={retry}>{tr("↻ повторить")}</button>}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
});

