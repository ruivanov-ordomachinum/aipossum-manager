// Форма модели (mockup-model-config.html): создание и правка остановленной модели — поля вместо JSON,
// веса локально / Hugging Face / URL, проверка репозитория HF и оценка памяти, предпросмотр payload.
import { useCallback, useEffect, useMemo, useState } from "react";
import { api, ApiError, atLeast, fmtBytes, isComfy, type Draft, type Engine, type HfResolve, type HfToken, type WeightsLibrary, type Model, type Node, type Sampling, type User, REASONING } from "./api";
import { usePoll } from "./usePoll";
import { locale, tr } from "./i18n";

const GiB = 2 ** 30;
const TASKS = [["chat_completions", "chat-completions"], ["completions", "completions"], ["embeddings", "embeddings"]];
const KV_VLLM = ["", "fp8", "fp8_e4m3", "fp8_e5m2"];
const KV_LLAMA = ["", "f16", "q8_0", "q4_0"];
/** Методы speculative decoding: value → method в --speculative-config ("draft" — без method, vLLM определяет его
 *  по config.json драфта: так работают DFlash и DSpark). nodraft — драфт-модель не нужна. */
const SPEC = [
  { v: "", label: tr("выключено") },
  { v: "draft", label: tr("Драфт-модель: DFlash, DSpark… (метод по config.json драфта)") },
  { v: "eagle3", label: tr("EAGLE-3 (драфт-модель)") },
  { v: "eagle", label: tr("EAGLE (драфт-модель)") },
  { v: "draft_model", label: tr("Малая модель того же семейства (draft_model)") },
  { v: "mtp", label: tr("MTP — головы внутри модели"), nodraft: true },
  { v: "dspark", label: tr("DSpark — встроен в модель (draft_sample_method — в прочих параметрах)"), nodraft: true },
  { v: "ngram", label: tr("n-gram по промпту"), nodraft: true },
];
/** llama.cpp: тип --spec-type. draft — "need" (файл .gguf обязателен), "opt" (MTP: голова в отдельном файле или
 *  внутри модели), "none" (n-gram). n/p — значения по умолчанию draft-n-max / p-min. */
const SPEC_LLAMA: { v: string; label: string; draft: "need" | "opt" | "none"; n?: number; p?: number }[] = [
  { v: "", label: tr("выключено"), draft: "none" },
  { v: "draft-dflash", label: "DFlash / DFlash2 (" + tr("файл драфта") + ")", draft: "need", n: 5, p: 0.75 },
  { v: "draft-dflash2", label: "DFlash2 — " + tr("отдельный тип") + " (" + tr("файл драфта") + ")", draft: "need", n: 5, p: 0.75 },
  { v: "draft-dspark", label: "DSpark (" + tr("файл драфта") + ")", draft: "need" },
  { v: "draft-eagle3", label: "EAGLE-3 (" + tr("файл драфта") + ")", draft: "need" },
  { v: "draft-mtp", label: tr("MTP — голова отдельным файлом или внутри модели"), draft: "opt", n: 4 },
  { v: "draft-simple", label: tr("Малая модель того же семейства"), draft: "need" },
  { v: "ngram-mod", label: tr("n-gram по промпту (без драфта)"), draft: "none" },
];
const KNOWN_SPEC = new Set([...SPEC.map((x) => x.v), ...SPEC_LLAMA.map((x) => x.v)]);
const noDraft = (m: string) => !!SPEC.find((x) => x.v === m)?.nodraft;
const llamaSpec = (m: string) => SPEC_LLAMA.find((x) => x.v === m);

export function errText(e: unknown): string {
  if (e instanceof ApiError) return e.details ? `${e.message}\n${JSON.stringify(e.details)}` : e.message;
  return String(e);
}

type Src = "local" | "hf" | "url";
interface F {
  name: string; display_name: string; engine: string; task: string; src: Src;
  path: string; sizeGiB: string; repo: string; revision: string; mode: "snapshot" | "file"; file: string;
  token: string; url: string; sha256: string;
  ctx: string; kvGiB: string; kvDtype: string; npar: string; batch: string; ngl: string; chatTemplate: string;
  quant: string; aliases: string; node: string; relocation: string; protected: boolean;
  extraArgs: string; env: string; mounts: string;
  // speculative: метод, число токенов, драфт (локально / HF), прочие ключи — JSON
  specMethod: string; specN: string; dSrc: "local" | "hf"; dPath: string; dRepo: string; dRev: string; dToken: string;
  dSizeGiB: string; specExtra: string;
  specP: string; dFile: string;    // llama.cpp: --spec-draft-p-min и файл .gguf драфта в репозитории HF
  // параметры генерации по умолчанию (sampling)
  sTemp: string; sTopP: string; sTopK: string; sMinP: string; sRep: string; sMax: string; sReason: string;
}

const SAMPLING: [keyof F, keyof Sampling, string, string][] = [
  ["sTemp", "temperature", "temperature", "0–2"], ["sTopP", "top_p", "top_p", "0–1"], ["sTopK", "top_k", "top_k", tr("-1 = выкл")],
  ["sMinP", "min_p", "min_p", "0–1"], ["sRep", "repetition_penalty", "repetition_penalty", tr("1 = выкл")],
  ["sMax", "max_tokens", tr("max_tokens ответа"), tr("напр. 16384")],
];

/** sampling модели → поля формы. Если sampling не задан, а в аргументах движка вписан --override-generation-config,
 *  он переносится в поля (и убирается из аргументов при сохранении). */
function samplingFields(m?: Model): { fields: Pick<F, "sTemp" | "sTopP" | "sTopK" | "sMinP" | "sRep" | "sMax" | "sReason">; args: string[] } {
  let sp: Record<string, unknown> = { ...(m?.sampling ?? {}) };
  let args = [...(m?.extra_args ?? [])];
  if (!m?.sampling) {
    const i = args.findIndex((a) => a === "--override-generation-config" || a.startsWith("--override-generation-config="));
    if (i >= 0) {
      const raw = args[i].includes("=") ? args[i].slice(args[i].indexOf("=") + 1) : args[i + 1];
      try {
        const g = JSON.parse(raw ?? "");
        const keys = ["temperature", "top_p", "top_k", "min_p", "repetition_penalty", "max_new_tokens"];
        if (g && typeof g === "object" && Object.keys(g).every((k) => keys.includes(k))) {
          sp = { ...g, max_tokens: g.max_new_tokens };
          args = args.filter((_, j) => j !== i && !(j === i + 1 && !args[i].includes("=")));
        }
      } catch { /* не JSON — оставить в аргументах как есть */ }
    }
  }
  const v = (k: string) => (sp[k] === undefined || sp[k] === null ? "" : String(sp[k]));
  return { fields: { sTemp: v("temperature"), sTopP: v("top_p"), sTopK: v("top_k"), sMinP: v("min_p"), sRep: v("repetition_penalty"),
    sMax: v("max_tokens"), sReason: v("reasoning") }, args };
}

function samplingBody(f: F): Sampling | null {
  const out: Record<string, number | string> = {};
  for (const [fk, key, label] of SAMPLING) {
    const t = String(f[fk]).trim();
    if (!t) continue;
    const x = Number(t);
    if (!Number.isFinite(x)) throw new Error(tr("параметры генерации: {0} — число", label));
    out[key] = key === "top_k" || key === "max_tokens" ? Math.round(x) : x;
  }
  if (f.sReason) out.reasoning = f.sReason;
  return Object.keys(out).length ? out as Sampling : null;
}

const gib = (b?: number) => (b ? String(+(b / GiB).toFixed(2)) : "");
/** Разбор строки как в shell (shlex): пробелы делят аргументы, '…' и "…" — нет, \ экранирует. */
export function shellSplit(line: string): string[] {
  const out: string[] = [];
  let cur = "", q: string | null = null, any = false;
  for (let i = 0; i < line.length; i++) {
    const c = line[i];
    if (q) {
      if (c === q) q = null;
      else if (c === "\\" && q === '"' && i + 1 < line.length) cur += line[++i];
      else cur += c;
    } else if (c === "'" || c === '"') { q = c; any = true; }
    else if (c === "\\" && i + 1 < line.length) { cur += line[++i]; any = true; }
    else if (/\s/.test(c)) { if (cur || any) out.push(cur); cur = ""; any = false; }
    else cur += c;
  }
  if (q) throw new Error(tr("аргументы: незакрытая кавычка в «{0}»", line));
  if (cur || any) out.push(cur);
  return out;
}
const quote = (a: string) => (/[\s'"\\]/.test(a) ? `'${a.replace(/'/g, `'\\''`)}'` : a);
const lines = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);

function fromModel(m?: Model): F {
  const w = m?.weights;
  const smp = samplingFields(m);
  return {
    name: m?.name ?? "", display_name: m?.display_name ?? "", engine: m?.engine ?? "", task: m?.task ?? "chat_completions",
    src: (w?.source_kind as Src) ?? "local", path: w?.local_path ?? "", sizeGiB: gib(w?.size_bytes),
    repo: w?.hf?.repo ?? "", revision: w?.hf?.revision ?? "main", mode: w?.hf?.mode ?? "snapshot", file: w?.hf?.file ?? "",
    token: w?.hf?.token_name ?? "", url: w?.url?.url ?? "", sha256: w?.url?.sha256 ?? w?.sha256 ?? "",
    ctx: m?.context_length ? String(m.context_length) : "", kvGiB: gib(m?.kv_cache_bytes), kvDtype: m?.kv_cache_dtype ?? "",
    npar: m?.n_parallel ? String(m.n_parallel) : "", batch: m?.batch_size ? String(m.batch_size) : "",
    ngl: m?.n_gpu_layers !== undefined ? String(m.n_gpu_layers) : "", chatTemplate: m?.chat_template ?? "",
    quant: m?.quant ?? "", aliases: (m?.aliases ?? []).join(", "), node: m?.placement_node_id ?? "",
    relocation: m?.relocation_policy ?? "", protected: !!m?.protected,
    extraArgs: smp.args.map(quote).join("\n"), ...smp.fields,
    env: Object.entries(m?.env ?? {}).map(([k, v]) => `${k}=${v}`).join("\n"),
    mounts: (m?.mounts ?? []).map((x) => `${x.source}:${x.target}${x.read_only === false ? ":rw" : ""}`).join("\n"),
    ...specFields(m?.speculative),
  };
}

function specFields(spec?: Record<string, unknown>) {
  const { method, num_speculative_tokens: nv, n_max: nl, p_min: pl, draft, model, ...rest } = (spec ?? {}) as Record<string, unknown>;
  const n = nv ?? nl;
  const d = draft as Draft | undefined;
  const known = typeof method === "string" && KNOWN_SPEC.has(method);
  if (method !== undefined && !known) rest.method = method;          // незнакомый метод — остаётся в JSON
  return {
    specMethod: !spec ? "" : known ? (method as string) : "draft",
    specN: n !== undefined ? String(n) : "",
    dSrc: (d?.source_kind ?? "local") as "local" | "hf",
    dPath: d?.local_path ?? (typeof model === "string" ? model : ""),
    dRepo: d?.hf?.repo ?? "", dRev: d?.hf?.revision ?? "main", dToken: d?.hf?.token_name ?? "",
    dSizeGiB: gib(d?.size_bytes),
    specExtra: Object.keys(rest).length ? JSON.stringify(rest, null, 2) : "",
    specP: pl !== undefined ? String(pl) : "", dFile: d?.hf?.file ?? "",
  };
}

function specBody(f: F, llama = false): Record<string, unknown> | null {
  if (!f.specMethod) return null;
  if (llama) {
    const ls = llamaSpec(f.specMethod);
    if (!ls) throw new Error(tr("speculative: выберите метод для llama.cpp"));
    const spec: Record<string, unknown> = { method: f.specMethod };
    if (f.specN.trim()) spec.n_max = Math.round(Number(f.specN));
    if (f.specP.trim()) spec.p_min = Number(f.specP);
    const has = f.dSrc === "local" ? !!f.dPath.trim() : !!f.dRepo.trim();
    if (ls.draft === "need" || (ls.draft === "opt" && has)) {
      const size = f.dSizeGiB.trim() ? Math.round(Number(f.dSizeGiB) * GiB) : undefined;
      spec.draft = f.dSrc === "local"
        ? { source_kind: "local", local_path: f.dPath.trim(), size_bytes: size }
        : { source_kind: "hf", hf: { repo: f.dRepo.trim(), revision: f.dRev.trim() || "main", file: f.dFile.trim(), token_name: f.dToken || undefined }, size_bytes: size };
    }
    return spec;
  }
  let extra: Record<string, unknown> = {};
  if (f.specExtra.trim()) {
    try { extra = JSON.parse(f.specExtra); } catch { throw new Error(tr("speculative: дополнительные параметры — невалидный JSON")); }
    if (typeof extra !== "object" || Array.isArray(extra) || extra === null) throw new Error(tr("speculative: дополнительные параметры — JSON-объект"));
  }
  const spec: Record<string, unknown> = { ...extra };
  if (f.specMethod !== "draft") spec.method = f.specMethod;
  if (f.specN.trim()) spec.num_speculative_tokens = Math.round(Number(f.specN));
  if (!noDraft(f.specMethod)) {
    const size = f.dSizeGiB.trim() ? Math.round(Number(f.dSizeGiB) * GiB) : undefined;
    spec.draft = f.dSrc === "local"
      ? { source_kind: "local", local_path: f.dPath.trim(), size_bytes: size }
      : { source_kind: "hf", hf: { repo: f.dRepo.trim(), revision: f.dRev.trim() || "main", token_name: f.dToken || undefined }, size_bytes: size };
  }
  return spec;
}

/** F → тело POST/PATCH. Ошибка разбора — исключение с текстом для пользователя. */
function toBody(f: F, llama: boolean, editing: boolean): Record<string, unknown> {
  const n = (s: string, mul = 1) => (s.trim() ? Math.round(Number(s) * mul) : null);
  if (isComfy(f.engine)) return comfyBody(f, editing, n);
  const weights: Record<string, unknown> = { source_kind: f.src, size_bytes: n(f.sizeGiB, GiB) ?? undefined };
  if (f.src === "local") weights.local_path = f.path.trim();
  if (f.src === "hf") {
    weights.hf = { repo: f.repo.trim(), revision: f.revision.trim() || "main", mode: llama ? "file" : f.mode,
      file: (llama || f.mode === "file") ? f.file.trim() : undefined, token_name: f.token || undefined };
  }
  if (f.src === "url") weights.url = { url: f.url.trim(), sha256: f.sha256.trim() || undefined };
  const env: Record<string, string> = {};
  for (const l of lines(f.env)) {
    const i = l.indexOf("=");
    if (i < 1) throw new Error(tr("env: «{0}» — нужно KEY=VALUE", l));
    env[l.slice(0, i)] = l.slice(i + 1);
  }
  const mounts = lines(f.mounts).map((l) => {
    const p = l.split(":");
    if (p.length < 2) throw new Error(tr("mounts: «{0}» — нужно /путь/на/узле:/путь/в/контейнере[:rw]", l));
    return { source: p[0], target: p[1], read_only: p[2] !== "rw" };
  });
  const speculative = specBody(f, llama);
  const body: Record<string, unknown> = {
    display_name: f.display_name.trim() || null, engine: f.engine, weights,
    context_length: n(f.ctx), kv_cache_bytes: n(f.kvGiB, GiB), kv_cache_dtype: f.kvDtype || null,
    n_parallel: n(f.npar), batch_size: llama ? n(f.batch) : null, n_gpu_layers: llama ? n(f.ngl) : null,
    chat_template: f.chatTemplate.trim() || null, quant: f.quant.trim() || null,
    aliases: f.aliases.split(",").map((x) => x.trim()).filter(Boolean),
    placement_node_id: f.node || null, relocation_policy: f.relocation || null, protected: f.protected,
    // строка разбирается как в shell: «--flag значение» — два аргумента, '{"a": 1}' в кавычках — один
    extra_args: lines(f.extraArgs).flatMap(shellSplit), env, mounts, speculative, sampling: samplingBody(f),
  };
  if (!editing) {
    body.name = f.name;
    body.task = f.task;
    for (const k of Object.keys(body)) if (body[k] === null) delete body[k];
  }
  return JSON.parse(JSON.stringify(body));
}

/** ComfyUI: весов нет — каталог моделей ComfyUI задан на странице «Веса», size_bytes = резерв памяти узла. */
function comfyBody(f: F, editing: boolean, n: (s: string, mul?: number) => number | null): Record<string, unknown> {
  const env: Record<string, string> = {};
  for (const l of lines(f.env)) {
    const i = l.indexOf("=");
    if (i < 1) throw new Error(tr("env: «{0}» — нужно KEY=VALUE", l));
    env[l.slice(0, i)] = l.slice(i + 1);
  }
  const body: Record<string, unknown> = {
    display_name: f.display_name.trim() || null, engine: f.engine,
    weights: { source_kind: "local", size_bytes: n(f.sizeGiB, GiB) ?? undefined },
    placement_node_id: f.node || null, relocation_policy: f.relocation || null, protected: f.protected,
    extra_args: lines(f.extraArgs).flatMap(shellSplit), env,
  };
  if (!editing) {
    body.name = f.name;
    body.task = "chat_completions";
    for (const k of Object.keys(body)) if (body[k] === null) delete body[k];
  }
  return JSON.parse(JSON.stringify(body));
}

type Cfg = HfResolve["config"];

/** «Проверить репозиторий»: состав, размер, commit, GGUF-файлы и config.json (для сверки драфта с моделью). */
export function HfCheck({ repo, revision, token, mode, file, llama, onSize, onRevision, onFile, onConfig }: {
  repo: string; revision: string; token: string; mode: "snapshot" | "file"; file?: string; llama?: boolean;
  onSize: (gibStr: string) => void; onRevision: (rev: string) => void; onFile?: (name: string) => void; onConfig?: (c: Cfg) => void;
}) {
  const [r, setR] = useState<HfResolve | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  async function check() {
    setErr(""); setBusy(true);
    try {
      const res = await api.hfResolve({ repo: repo.trim(), revision: revision.trim() || "main", mode,
        file: mode === "file" ? file?.trim() || undefined : undefined, token_name: token || undefined });
      setR(res);
      onConfig?.(res.config);
      if (res.size_bytes && (mode === "snapshot" || file)) onSize(gib(res.size_bytes));
    } catch (e) {
      setR(null);
      onConfig?.(undefined);
      setErr(errText(e));
    } finally { setBusy(false); }
  }
  const c = r?.config;
  return (
    <div style={{ gridColumn: "1 / -1" }}>
      <div className="row">
        <button className="btn" disabled={!/^[^/\s]+\/[^/\s]+$/.test(repo.trim()) || busy} onClick={check}>
          {busy ? tr("Проверяю…") : tr("Проверить репозиторий")}
        </button>
        {r && (
          <span className="dim small">
            {r.files.length} {tr("файл(ов),")} <b>{fmtBytes(r.size_bytes)}</b>{r.commit ? ` · commit ${r.commit.slice(0, 10)}` : ""}
            {r.gated ? " · gated" : ""}{r.private ? tr(" · приватный") : ""}
            {c?.architectures?.length ? ` · ${c.architectures.join(", ")}` : ""}{c?.vocab_size ? ` · vocab ${c.vocab_size}` : ""}
            {!llama && mode === "snapshot" && !r.has_safetensors ? tr(" · нет safetensors — vLLM может не загрузить") : ""}
          </span>
        )}
        {r?.commit && revision !== r.commit && (
          <button className="btn" title={tr("ветка main может сдвинуться — commit фиксирует ровно эти веса")}
            onClick={() => onRevision(r.commit!)}>{tr("Закрепить на commit")}</button>
        )}
      </div>
      {r && onFile && (llama || mode === "file") && r.gguf.length > 0 && (
        <div className="row small" style={{ marginTop: 6 }}>
          <span className="dim">{tr("GGUF в репозитории:")}</span>
          {r.gguf.filter((g) => !/-0000[2-9]-of-|-000[1-9]\d-of-/.test(g.name)).map((g) => (
            <button key={g.name} className={`btn ${file === g.name ? "primary" : ""}`} style={{ padding: "3px 8px" }}
              onClick={() => onFile(g.name)}>{g.name} · {fmtBytes(g.size_bytes)}</button>
          ))}
        </div>
      )}
      {err && <div className="err small">{err}</div>}
    </div>
  );
}

export function TokensPanel({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  const load = useCallback(() => api.hfTokens(), []);
  const { data, refresh } = usePoll<HfToken[]>(load, 60000, onAuthLost);
  const [name, setName] = useState("");
  const [token, setToken] = useState("");
  const [err, setErr] = useState("");
  const [hosts, setHosts] = useState("huggingface.co");
  const [adding, setAdding] = useState(false);
  const admin = atLeast(user, "admin");
  const split = (s: string) => s.split(/[\s,]+/).filter(Boolean);
  const close = () => { setAdding(false); setName(""); setToken(""); setHosts("huggingface.co"); };
  function editHosts(t: HfToken) {
    const v = window.prompt(tr("Кому отдавать токен {0}: хосты через запятую, без https://", t.name), t.hosts.join(", "));
    if (v !== null && split(v).length) void act(() => api.setTokenHosts(t.id, split(v)));
  }
  async function act(f: () => Promise<unknown>) {
    setErr("");
    try { await f(); refresh(); } catch (e) { setErr(errText(e)); }
  }
  return (
    <div className="panel">
      <h2 className="row" style={{ justifyContent: "space-between" }}>
        <span>{tr("Токены для скачивания")} <span className="hint">{tr("хранятся зашифрованными (AES-256-GCM), значение не показывается; отправляются только своим хостам и только по https")}</span></span>
        {admin && !adding && <button className="btn" onClick={() => setAdding(true)}>{tr("+ Добавить токен")}</button>}
      </h2>
      <table>
        <tbody>
          {data?.length === 0 && <tr><td className="dim">{tr("Токенов нет — публичные модели качаются анонимно.")}</td></tr>}
          {data?.map((t) => (
            <tr key={t.id}>
              <td>{t.name}</td>
              <td>{t.hosts.join(", ")}{admin && <> <button className="btn" title={tr("Кому отдавать токен")} onClick={() => editHosts(t)}>{tr("Изменить")}</button></>}</td>
              <td className="dim">{tr("добавлен")} {t.rotated_at_ms ? new Date(t.rotated_at_ms).toLocaleString(locale()) : "—"}</td>
              {admin && <td style={{ width: 120 }}><button className="btn danger" onClick={() => window.confirm(tr("Удалить токен {0}?", t.name)) && act(() => api.deleteHfToken(t.id))}>{tr("Удалить")}</button></td>}
            </tr>
          ))}
        </tbody>
      </table>
      {admin && adding && (
        <div className="row" style={{ marginTop: 10 }}>
          <input placeholder={tr("имя, напр. hf-main")} value={name} onChange={(e) => setName(e.target.value)} />
          <input type="password" autoComplete="off" placeholder="hf_…" value={token} onChange={(e) => setToken(e.target.value)} style={{ minWidth: 260 }} />
          <input list="token-hosts" title={tr("Кому отдавать токен")} value={hosts} onChange={(e) => setHosts(e.target.value)} />
          <datalist id="token-hosts"><option value="huggingface.co" /><option value="civitai.com" /></datalist>
          <button className="btn primary" disabled={!/^[A-Za-z0-9._-]{1,64}$/.test(name) || token.length < 8 || !split(hosts).length}
            onClick={() => act(async () => { await api.createHfToken(name, token, split(hosts)); close(); })}>{tr("Сохранить")}</button>
          <button className="btn" onClick={close}>{tr("Отмена")}</button>
        </div>
      )}
      {err && <div className="err small">{err}</div>}
    </div>
  );
}

export function ModelForm({ engines, nodes, model, onDone, onCancel, onAuthLost, notice }: {
  engines: Engine[]; nodes: Node[]; model?: Model; onDone: (m: Model) => void; onCancel?: () => void; onAuthLost: () => void;
  notice?: string;
}) {
  const editing = !!model;
  const [f, setF] = useState<F>(() => fromModel(model));
  const set = (p: Partial<F>) => setF((x) => ({ ...x, ...p }));
  const inp = (k: keyof F) => ({ value: f[k] as string, onChange: (e: { target: { value: string } }) => set({ [k]: e.target.value } as Partial<F>) });
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [mainCfg, setMainCfg] = useState<Cfg>();
  const [draftCfg, setDraftCfg] = useState<Cfg>();
  const loadTokens = useCallback(() => api.hfTokens(), []);
  const { data: tokens } = usePoll<HfToken[]>(loadTokens, 60000, onAuthLost);
  const loadLib = useCallback(() => api.weights(), []);
  const { data: lib } = usePoll<WeightsLibrary>(loadLib, 60000, onAuthLost);
  // библиотека весов → подсказки к путям: каталоги (vLLM, драфт) и файлы GGUF (llama.cpp)
  const libOpt = (want: "dir" | "gguf") => [...new Map<string, string>((lib?.entries ?? [])
    .filter((e) => e.complete && (want === "gguf" ? e.path.endsWith(".gguf") : e.kind === "dir" || (e.kind === "hf" && e.format !== "gguf")))
    .map((e) => [e.path, `${e.repo ? `${e.repo} · ` : ""}${fmtBytes(e.size_bytes)}${e.used_by.length ? ` · ${[...new Set(e.used_by.map((u) => u.name))].join(", ")}` : ""}`] as [string, string])
    .concat(want === "gguf" ? (lib?.gguf_files ?? []).map((g) => [g.path, `${g.repo ? `${g.repo} · ` : ""}HF · ${g.node_name}`] as [string, string]) : [])).entries()];
  const sizeOf = (p: string) => lib?.entries.find((e) => e.path === p.trim())?.size_bytes;

  useEffect(() => {
    if (!f.engine && engines.length) set({ engine: (engines.find((e) => e.engine === "vllm" && e.status === "ready") ?? engines.find((e) => e.engine === "vllm") ?? engines[0]).env_id });
  }, [engines, f.engine]);
  const llama = f.engine.startsWith("llama.cpp");
  const comfy = isComfy(f.engine);
  const sizeOk = comfy ? Number(f.sizeGiB) >= 1 : Number(f.sizeGiB) > 0;

  const preview = useMemo(() => {
    try { return { body: toBody(f, llama, editing), err: "" }; } catch (e) { return { body: null, err: String((e as Error).message) }; }
  }, [f, llama, editing]);

  const lsp = llama ? llamaSpec(f.specMethod) : undefined;
  const draftShown = comfy ? false : llama ? !!lsp && lsp.draft !== "none" : !!f.specMethod && !noDraft(f.specMethod);
  const draftNeeded = llama ? lsp?.draft === "need" : draftShown;
  const draftB = draftShown ? Number(f.dSizeGiB || 0) * GiB : 0;
  const weightsB = Number(f.sizeGiB || 0) * GiB + draftB;
  const kvB = comfy ? 0 : Number(f.kvGiB || 0) * GiB;
  const node = nodes.find((n) => n.id === f.node) ?? nodes[0];
  const free = node?.telemetry?.memory_total && node.telemetry.memory_used !== undefined
    ? node.telemetry.memory_total - node.telemetry.memory_used : undefined;

  const nameOk = editing || /^[a-z0-9-]{1,64}$/.test(f.name);
  const env = engines.find((e) => e.env_id === f.engine);
  const envReady = env?.status === "ready";
  const srcOk = comfy ? !!lib?.comfy?.models_dir : f.src === "local" ? f.path.startsWith("/") : f.src === "hf" ? /^[^/\s]+\/[^/\s]+$/.test(f.repo.trim()) && (!(llama || f.mode === "file") || !!f.file.trim())
    : /^https?:\/\//.test(f.url.trim());

  const draftOk = !draftNeeded || (f.dSrc === "local" ? f.dPath.startsWith("/") && (!llama || f.dPath.trim().endsWith(".gguf"))
    : /^[^/\s]+\/[^/\s]+$/.test(f.dRepo.trim()) && (!llama || f.dFile.trim().endsWith(".gguf")));
  const vocabClash = draftNeeded && mainCfg?.vocab_size && draftCfg?.vocab_size && mainCfg.vocab_size !== draftCfg.vocab_size;

  async function submit(start: boolean) {
    if (!preview.body) return;
    setErr(""); setBusy(true);
    try {
      const body = { ...preview.body };
      // веса не менялись — не отправляем: иначе CP сбросит отметку «скачаны»
      if (editing && JSON.stringify(body.weights) === JSON.stringify(toBody(fromModel(model), llama, true).weights)) delete body.weights;
      let m = editing ? await api.updateModel(model!.id, body) : await api.createModel(body);
      if (start) { await api.startModel(m.id); m = { ...m, status: "queued" }; }
      onDone(m);
    } catch (e) {
      setErr(errText(e));
    } finally { setBusy(false); }
  }

  return (
    <div className="panel">
      <h2>{editing ? <>{tr("Настройка модели")} <b>{model!.name}</b></> : tr("Новая модель")}
        <span className="hint">{editing ? tr("модель остановлена — изменения применятся при следующем запуске") : tr("веса — каталог на узле, репозиторий Hugging Face или URL")}</span></h2>
      {notice && !editing && <div className="ok small" style={{ marginBottom: 10 }}>{tr("Модель «")}{notice}{tr("» создана — её карточка открыта в списке выше; параметры меняются там кнопкой «Изменить параметры». Эта форма очищена для следующей модели.")}</div>}
      <datalist id="lib-dir">{libOpt("dir").map(([p, l]) => <option key={p} value={p} label={l} />)}</datalist>
      <datalist id="lib-gguf">{libOpt("gguf").map(([p, l]) => <option key={p} value={p} label={l} />)}</datalist>
      <div className="form-cols">
        <div>
          <div className="fsec">{tr("Общие параметры")}</div>
          <div className="grid">
            <label>{tr("Имя (a-z0-9-)")}{editing ? tr(" — не меняется") : " *"}<input value={f.name} disabled={editing} placeholder="qwen3-8b"
              title={tr("имя модели в шлюзе: строчные латинские буквы, цифры и дефис; заглавные и точки заменяются автоматически")}
              onChange={(e) => set({ name: e.target.value.toLowerCase().replace(/[^a-z0-9-]+/g, "-").slice(0, 64) })} /></label>
            <label>{tr("Отображаемое имя")}<input {...inp("display_name")} placeholder="Qwen3 8B" /></label>
            <label>{tr("Движок и версия *")}
              <select {...inp("engine")}>
                {engines.map((e) => <option key={e.env_id} value={e.env_id}>{e.env_id}{e.status !== "ready" ? tr(" — не установлен") : ""}</option>)}
              </select>
            </label>
            {!comfy && <label>{tr("Тип нагрузки")}
              <select {...inp("task")} disabled={editing}>{TASKS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}</select>
            </label>}
          </div>

          {comfy && <>
            <div className="fsec">ComfyUI</div>
            <div className="grid">
              <label>{tr("Резерв памяти, GiB *")}<input {...inp("sizeGiB")} placeholder="40" /></label>
              <div className="dim small" style={{ gridColumn: "span 2" }}>
                {tr("ComfyUI грузит модели по ходу workflow, поэтому менеджер не знает его пик заранее: укажите, сколько памяти узла держать за ним (FLUX/Wan — 40–70 GiB). Размещение учитывает резерв рядом с LLM.")}
              </div>
              <div className="small" style={{ gridColumn: "span 3" }}>{tr("Модели ComfyUI: ")}{lib?.comfy?.models_dir
                ? <code>{lib.comfy.models_dir}</code>
                : <span className="warn">{tr("каталог не задан — укажите его на странице «Веса» → «Модели ComfyUI»")}</span>}
                <span className="dim">{tr(" (только чтение; user, input и output рядом с ним — запись)")}</span></div>
            </div>
          </>}

          {!comfy && <>
          <div className="fsec">{tr("Веса модели")}</div>
          <div className="tabs small">
            {(["local", "hf", "url"] as Src[]).map((s) => (
              <button key={s} className={f.src === s ? "on" : ""} onClick={() => set({ src: s })}>
                {s === "local" ? tr("Локально на узле") : s === "hf" ? "Hugging Face" : "URL"}
              </button>
            ))}
          </div>
          <div className="grid">
            {f.src === "local" && <label style={{ gridColumn: "span 2" }}>{tr("Путь на узле *")}{llama ? tr(" (файл .gguf, первый шард)") : tr(" (каталог)")}
              <input {...inp("path")} list={llama ? "lib-gguf" : "lib-dir"} placeholder={llama ? tr("/home/user/models/gguf/…/model.gguf — или выберите из библиотеки") : tr("/home/user/models/vllm/… — или выберите из библиотеки")}
                onChange={(e) => { const sz = sizeOf(e.target.value); set({ path: e.target.value, ...(sz && !f.sizeGiB ? { sizeGiB: gib(sz) } : {}) }); }} /></label>}
            {f.src === "hf" && <>
              <label>repo_id *<input {...inp("repo")} placeholder="Qwen/Qwen3-8B" /></label>
              <label>revision<input {...inp("revision")} placeholder={tr("main или commit")} /></label>
              {!llama && <label>{tr("Что качать")}
                <select value={f.mode} onChange={(e) => set({ mode: e.target.value as F["mode"] })}>
                  <option value="snapshot">{tr("весь репозиторий (safetensors)")}</option><option value="file">{tr("один файл")}</option>
                </select></label>}
              {(llama || f.mode === "file") && <label>{tr("Файл *")}{llama ? tr(" (.gguf; шарды скачаются все)") : ""}<input {...inp("file")} placeholder="model-Q4_K_M.gguf" /></label>}
              <label>{tr("Токен HF")}
                <select {...inp("token")}>
                  <option value="">{tr("анонимно (публичная модель)")}</option>
                  {tokens?.map((t) => <option key={t.id} value={t.name}>{t.name}</option>)}
                </select>
                <span className="dim small">{tr("токены добавляются на вкладке «Веса»")}</span>
              </label>
              <HfCheck repo={f.repo} revision={f.revision} token={f.token} mode={llama ? "file" : f.mode} file={f.file} llama={llama}
                onSize={(v) => set({ sizeGiB: v })} onRevision={(v) => set({ revision: v })} onFile={(v) => set({ file: v })} onConfig={setMainCfg} />
            </>}
            {f.src === "url" && <>
              <label style={{ gridColumn: "span 2" }}>{tr("URL файла *")}<input {...inp("url")} placeholder="https://…/model.gguf" /></label>
              <label>{tr("sha256 (проверка)")}<input {...inp("sha256")} placeholder={tr("64 hex, необязательно")} /></label>
            </>}
            <label>{tr("Размер весов, GiB")}<input {...inp("sizeGiB")} placeholder={f.src === "hf" ? tr("заполнит «Проверить»") : "21"} /></label>
          </div>
          {f.src !== "local" && <div className="dim small">{tr("Агент скачает веса в кэш узла при первом запуске (с докачкой и проверкой sha256); прогресс — в статусе модели.")}</div>}

          <div className="fsec">{tr("Параметры запуска")}</div>
          <div className="grid">
            <label>{tr("Контекст, токенов")}<input {...inp("ctx")} placeholder="32768" /></label>
            <label>KV-cache, GiB<input {...inp("kvGiB")} placeholder="16" /></label>
            <label>{tr("Тип KV-cache")}
              <select {...inp("kvDtype")}>{(llama ? KV_LLAMA : KV_VLLM).map((v) => <option key={v} value={v}>{v || tr("по умолчанию")}</option>)}</select>
            </label>
            <label>{tr("Параллельных запросов")}<input {...inp("npar")} placeholder="8" /></label>
            {llama && <label>Batch size<input {...inp("batch")} placeholder="2048" /></label>}
            {llama && <label>{tr("Слоёв на GPU")}<input {...inp("ngl")} placeholder={tr("все")} /></label>}
            <label style={{ gridColumn: "span 2" }}>chat_template<input {...inp("chatTemplate")} placeholder={tr("из модели; или путь к .jinja на узле")} /></label>
            <label>{tr("Квантизация (подпись)")}<input {...inp("quant")} placeholder="fp8, Q4_K_M…" /></label>
            <label>{tr("Псевдонимы в шлюзе")}<input {...inp("aliases")} placeholder="ornith-1.5, …" /></label>
          </div>
          </>}

          <div className="fsec">{tr("Размещение")}</div>
          <div className="grid">
            <label>{tr("Узел")}
              <select {...inp("node")}>
                <option value="">{tr("авто (где помещается)")}</option>
                {nodes.map((n) => {
                  const t = n.telemetry;
                  const fr = t?.memory_total && t.memory_used !== undefined ? tr(" · свободно {0}", fmtBytes(t.memory_total - t.memory_used)) : "";
                  return <option key={n.id} value={n.id}>{n.name} ({n.status}{fr})</option>;
                })}
              </select>
            </label>
            <label>{tr("При потере узла")}
              <select {...inp("relocation")}>
                <option value="">{tr("по умолчанию")}</option><option value="migrate">{tr("перенести на другой узел")}</option><option value="stop">{tr("остановить")}</option>
              </select>
            </label>
            <label className="check"><input type="checkbox" checked={f.protected} onChange={(e) => set({ protected: e.target.checked })} /> {tr("защищена от термо-остановки")}</label>
          </div>

          {llama && !comfy && <>
            <div className="fsec">Speculative decoding</div>
            <div className="grid">
              <label style={{ gridColumn: "span 2" }}>{tr("Метод")}
                <select value={f.specMethod} onChange={(e) => {
                  const x = llamaSpec(e.target.value);
                  set({ specMethod: e.target.value, ...(x?.n !== undefined && !f.specN ? { specN: String(x.n) } : {}),
                    ...(x?.p !== undefined && !f.specP ? { specP: String(x.p) } : {}) });
                }}>{SPEC_LLAMA.map((x) => <option key={x.v} value={x.v}>{x.label}</option>)}</select>
              </label>
              {f.specMethod && <label>{tr("Токенов драфта за шаг (n-max)")}<input {...inp("specN")} placeholder="5" /></label>}
              {f.specMethod && f.specMethod.startsWith("draft-") && <label>{tr("Порог уверенности (p-min)")}<input {...inp("specP")} placeholder="0.75" /></label>}
            </div>
            {draftShown && <>
              <div className="tabs small" style={{ marginTop: 8 }}>
                {(["local", "hf"] as const).map((s) => (
                  <button key={s} className={f.dSrc === s ? "on" : ""} onClick={() => set({ dSrc: s })}>
                    {s === "local" ? tr("Драфт локально на узле") : tr("Драфт с Hugging Face")}
                  </button>
                ))}
              </div>
              <div className="grid">
                {f.dSrc === "local" && <label style={{ gridColumn: "span 2" }}>{tr("Файл драфта на узле (.gguf)")}{draftNeeded ? " *" : ""}
                  <input {...inp("dPath")} list="lib-gguf" placeholder={tr("/home/user/models/hub/…/draft.gguf — или из библиотеки")}
                    onChange={(e) => { const sz = sizeOf(e.target.value); set({ dPath: e.target.value, ...(sz && !f.dSizeGiB ? { dSizeGiB: gib(sz) } : {}) }); }} /></label>}
                {f.dSrc === "hf" && <>
                  <label>{tr("repo_id драфта")}{draftNeeded ? " *" : ""}<input {...inp("dRepo")} placeholder="nazeshinjite/Qwen3.8-Flash-Next-DFlash2-GGUF" /></label>
                  <label>revision<input {...inp("dRev")} placeholder={tr("main или commit")} /></label>
                  <label>{tr("Файл драфта (.gguf)")}{draftNeeded ? " *" : ""}<input {...inp("dFile")} placeholder="Qwen3.8-Flash-Next-DFlash2-Q4_0.gguf" /></label>
                  <label>{tr("Токен HF")}
                    <select {...inp("dToken")}>
                      <option value="">{tr("анонимно (публичная модель)")}</option>
                      {tokens?.map((t) => <option key={t.id} value={t.name}>{t.name}</option>)}
                    </select>
                  </label>
                  <HfCheck repo={f.dRepo} revision={f.dRev} token={f.dToken} mode="file" file={f.dFile} llama
                    onSize={(v) => set({ dSizeGiB: v })} onRevision={(v) => set({ dRev: v })} onFile={(v) => set({ dFile: v })} />
                </>}
                <label>{tr("Размер драфта, GiB")}<input {...inp("dSizeGiB")} placeholder={f.dSrc === "hf" ? tr("заполнит «Проверить»") : "0.33"} /></label>
              </div>
              <div className="dim small">{tr("Драфт должен быть сделан для этой модели (тот же токенайзер).")} {f.dSrc === "hf" ? tr("Агент сам скачает файл на тот узел, где запускается модель (и на любой другой при переносе); ") : tr("Файл должен быть на узле запуска; ")}{tr("CP смонтирует его и добавит -md, --spec-type, --spec-draft-n-max, --spec-draft-p-min.")} {f.specMethod.includes("dflash") ? tr("DFlash держит ещё ~3 GiB буферов — добавьте их к KV-cache.") : ""}</div>
            </>}
          </>}

          {!llama && !comfy && <>
            <div className="fsec">Speculative decoding</div>
            <div className="grid">
              <label style={{ gridColumn: "span 2" }}>{tr("Метод")}
                <select {...inp("specMethod")}>{SPEC.map((x) => <option key={x.v} value={x.v}>{x.label}</option>)}</select>
              </label>
              {f.specMethod && <label>{tr("Токенов за шаг")}<input {...inp("specN")} placeholder="4" /></label>}
            </div>
            {draftNeeded && <>
              <div className="tabs small" style={{ marginTop: 8 }}>
                {(["local", "hf"] as const).map((s) => (
                  <button key={s} className={f.dSrc === s ? "on" : ""} onClick={() => set({ dSrc: s })}>
                    {s === "local" ? tr("Драфт локально на узле") : tr("Драфт с Hugging Face")}
                  </button>
                ))}
              </div>
              <div className="grid">
                {f.dSrc === "local" && <label style={{ gridColumn: "span 2" }}>{tr("Каталог драфта на узле *")}
                  <input {...inp("dPath")} list="lib-dir" placeholder={tr("/home/user/models/vllm/ornith-dflash2 — или из библиотеки")}
                    onChange={(e) => { const sz = sizeOf(e.target.value); set({ dPath: e.target.value, ...(sz && !f.dSizeGiB ? { dSizeGiB: gib(sz) } : {}) }); }} /></label>}
                {f.dSrc === "hf" && <>
                  <label>{tr("repo_id драфта *")}<input {...inp("dRepo")} placeholder="z-lab/…-DFlash" /></label>
                  <label>revision<input {...inp("dRev")} placeholder={tr("main или commit")} /></label>
                  <label>{tr("Токен HF")}
                    <select {...inp("dToken")}>
                      <option value="">{tr("анонимно (публичная модель)")}</option>
                      {tokens?.map((t) => <option key={t.id} value={t.name}>{t.name}</option>)}
                    </select>
                  </label>
                  <HfCheck repo={f.dRepo} revision={f.dRev} token={f.dToken} mode="snapshot"
                    onSize={(v) => set({ dSizeGiB: v })} onRevision={(v) => set({ dRev: v })} onConfig={setDraftCfg} />
                </>}
                <label>{tr("Размер драфта, GiB")}<input {...inp("dSizeGiB")} placeholder={f.dSrc === "hf" ? tr("заполнит «Проверить»") : "1"} /></label>
              </div>
              <div className="dim small">{tr("Драфт должен быть сделан для этой модели (тот же токенайзер).")} {f.dSrc === "hf" ? tr("Агент скачает его в кэш узла вместе с весами модели; ") : ""}{tr("CP сам смонтирует каталог в контейнер и подставит путь в --speculative-config.")}</div>
              {vocabClash && <div className="warn small">{tr("Словари не совпадают: у модели vocab")} {mainCfg!.vocab_size}{tr(", у драфта")} {draftCfg!.vocab_size} {tr("— драфт, похоже, от другой модели.")}</div>}
            </>}
            {f.specMethod && <details className="fsec-d"><summary>{tr("Прочие параметры speculative (JSON)")}</summary>
              <textarea rows={3} style={{ width: "100%", marginTop: 6 }} {...inp("specExtra")} placeholder={'{"prompt_lookup_max": 4}'} />
            </details>}
          </>}

          {!comfy && <details className="fsec-d" open={SAMPLING.some(([k]) => String(f[k]).trim() !== "") || !!f.sReason}>
            <summary>{tr("Параметры генерации по умолчанию")}</summary>
            <div className="dim small" style={{ marginTop: 6 }}>{tr("Применяются, когда клиент (приложение, чат) не прислал параметр сам; пусто — как в generation_config.json модели.")}
              {llama ? " llama-server: --temp, --top-p, --top-k, --min-p, --repeat-penalty, --n-predict." : tr(" CP передаёт их vLLM как --override-generation-config, уровень рассуждений — --default-chat-template-kwargs.")} {tr("Меняются при перезапуске модели.")}</div>
            <div className="grid" style={{ marginTop: 8 }}>
              {SAMPLING.map(([k, , label, ph]) => <label key={k}>{label}<input {...inp(k)} placeholder={ph} /></label>)}
              <label>{tr("Рассуждения по умолчанию")}
                <select {...inp("sReason")}>
                  <option value="">{tr("как в шаблоне модели")}</option>
                  {REASONING.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                </select>
              </label>
            </div>
          </details>}

          <details className="fsec-d">
            <summary>{comfy ? tr("Дополнительно: аргументы ComfyUI, env") : tr("Дополнительно: аргументы движка, env, монтирования")}</summary>
            <div className="grid" style={{ marginTop: 8 }}>
              <label>{tr("Аргументы движка (как в командной строке; значения с пробелами — в кавычках)")}<textarea rows={5} {...inp("extraArgs")} placeholder={comfy ? "--lowvram\n--preview-method\nauto" : "--enable-auto-tool-choice\n--tool-call-parser\nqwen3_xml"} /></label>
              <label>{tr("Переменные окружения (KEY=VALUE)")}<textarea rows={5} {...inp("env")} placeholder="MAX_JOBS=2" /></label>
              {!comfy && <label>{tr("Монтирования (узел:контейнер[:rw])")}<textarea rows={5} {...inp("mounts")} placeholder="/home/user/.cache/flashinfer:/root/.cache/flashinfer:rw" /></label>}
            </div>
          </details>

          <div className="row" style={{ marginTop: 14 }}>
            {editing ? <>
              <button className="btn primary" disabled={!srcOk || !draftOk || !preview.body || busy} onClick={() => submit(false)}>{tr("Сохранить")}</button>
              <button className="btn" disabled={!srcOk || !draftOk || !envReady || !sizeOk || !preview.body || busy} onClick={() => submit(true)}>{tr("Сохранить и запустить")}</button>
            </> : <>
              <button className="btn primary" disabled={!nameOk || !srcOk || !draftOk || !envReady || !sizeOk || !preview.body || busy} onClick={() => submit(true)}>{tr("Создать и запустить")}</button>
              <button className="btn" disabled={!nameOk || !srcOk || !draftOk || !preview.body || busy} onClick={() => submit(false)}>{tr("Создать")}</button>
            </>}
            {onCancel && <button className="btn" onClick={onCancel}>{tr("Отмена")}</button>}
          </div>
          {(() => {
            const why = [
              !sizeOk && comfy && tr("укажите резерв памяти для ComfyUI, не меньше 1 GiB"),
              !srcOk && comfy && tr("задайте каталог моделей ComfyUI на странице «Веса»"),
              !sizeOk && !comfy && tr("укажите размер весов, GiB — без него проверка памяти не знает, сколько займёт модель (для GGUF с Engram — только основная часть)"),
              !nameOk && tr("укажите имя (a-z, 0-9, -)"),
              !srcOk && !comfy && (f.src === "local" ? tr("укажите абсолютный путь к весам") : f.src === "hf" ? tr("укажите repo_id (owner/name)") + ((llama || f.mode === "file") ? tr(" и файл") : "") : tr("укажите http(s) URL")),
              !draftOk && (f.dSrc === "local" ? tr("укажите абсолютный путь к драфту speculative") + (llama ? " (.gguf)" : "") : tr("укажите repo_id драфта (owner/name)") + (llama ? tr(" и файл .gguf") : "")),
              env && !envReady && tr("окружение {0} не установлено на узлах ({1}) — модель можно создать, но запустить — после установки на вкладке «Движки»", env.env_id, env.status),
            ].filter(Boolean);
            return why.length ? <div className="warn small" style={{ marginTop: 8 }}>{why.join("; ")}</div> : null;
          })()}
          {(err || preview.err) && <div className="err small">{err || preview.err}</div>}
        </div>

        <div>
          <div className="fsec">{tr("Память (unified pool)")}</div>
          <div className="metric">
            <div className="mt"><span>{comfy ? tr("Резерв ComfyUI") : tr("Веса")}</span><span>{f.sizeGiB ? `${f.sizeGiB} GiB` : "—"}</span></div>
            {draftShown && <div className="mt"><span>{tr("Драфт speculative")}</span><span>{f.dSizeGiB ? `${f.dSizeGiB} GiB` : "—"}</span></div>}
            {!comfy && <div className="mt"><span>KV-cache{draftShown && !llama ? tr(" (вместе с драфтом)") : ""}</span><span>{f.kvGiB ? `${f.kvGiB} GiB` : "—"}</span></div>}
            <div className="mt"><span>{tr("+ накладные движка")}</span><span>{tr("по настройке CP")}</span></div>
            <div className="mv">{weightsB + kvB ? tr("≈ {0} + накладные", fmtBytes(weightsB + kvB)) : "—"}</div>
            {free !== undefined && <div className="dim small" style={{ marginTop: 6 }}>{tr("Сейчас свободно на")} {node?.name}: <b>{fmtBytes(free)}</b> {tr("из")} {fmtBytes(node?.telemetry?.memory_total)}.
              {weightsB + kvB > free ? <span className="warn"> {tr("Не помещается рядом с работающими моделями.")}</span> : null}</div>}
            <div className="dim small" style={{ marginTop: 6 }}>{tr("Точная проверка (fit) — в карточке модели после сохранения и при запуске.")}</div>
          </div>
          <div className="fsec">{tr("Предпросмотр payload (")}{editing ? `PATCH /api/v1/models/${model!.name}` : "POST /api/v1/models"})</div>
          <pre className="payload">{preview.body ? JSON.stringify(preview.body, null, 2) : preview.err}</pre>
        </div>
      </div>
    </div>
  );
}
