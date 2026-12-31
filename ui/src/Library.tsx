// Библиотека весов: что лежит на узлах (каталоги моделей, GGUF, кэш HF/URL), кто это использует,
// скачать заранее, удалить неиспользуемое. Опись делает агент; страница просит обновить её при открытии.
import { useCallback, useEffect, useRef, useState } from "react";
import { api, atLeast, fmtAgo, fmtBytes, type HfToken, type User, type WeightsEntry } from "./api";
import { ComfyLibrary } from "./ComfyLibrary";
import { errText, HfCheck, TokensPanel } from "./ModelForm";
import { usePoll } from "./usePoll";
import { tr } from "./i18n";

const GiB = 2 ** 30;
const KIND = { dir: tr("каталог"), gguf: "GGUF", hf: tr("кэш HF"), url: tr("кэш URL"), comfy: "ComfyUI" } as const;
type Filter = "all" | "unused" | "cache";

function rel(path: string, roots: string[]): string {
  const r = roots.find((x) => path.startsWith(x.replace(/\/$/, "") + "/"));
  return r ? path.slice(r.replace(/\/$/, "").length + 1) : path;
}

export function Library({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  const load = useCallback(() => Promise.all([api.weights(), api.nodes()]), []);
  const { data, err, refresh } = usePoll(load, 4000, onAuthLost);
  const [lib, nodes] = data ?? [undefined, []];
  const [actionErr, setActionErr] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [fetching, setFetching] = useState(false);
  const operator = atLeast(user, "operator");
  const admin = atLeast(user, "admin");
  const asked = useRef(false);

  async function act(f: () => Promise<unknown>) {
    setActionErr("");
    try { await f(); refresh(); } catch (e) { setActionErr(errText(e)); }
  }

  // опись старше 2 минут (или её нет) — попросить агентов обновить, один раз за открытие страницы
  useEffect(() => {
    if (!lib || asked.current || !operator) return;
    asked.current = true;
    const old = !lib.scans.length || lib.scans.some((s) => Date.now() - s.scanned_at_ms > 120e3);
    if (old && nodes.some((n) => n.status === "online")) void act(() => api.scanWeights());
  }, [lib, nodes, operator]);

  const entries = (lib?.entries ?? []).filter((e) => e.kind !== "comfy");   // модели ComfyUI — своя панель ниже
  const unused = entries.filter((e) => !e.used_by.length);
  const shown = filter === "unused" ? unused : filter === "cache" ? entries.filter((e) => e.kind === "hf" || e.kind === "url") : entries;
  const total = entries.reduce((s, e) => s + e.size_bytes, 0);
  const unusedB = unused.reduce((s, e) => s + e.size_bytes, 0);
  const active = (lib?.operations ?? []).filter((o) => o.status === "queued" || o.status === "running");
  const recentFail = (lib?.operations ?? []).filter((o) => o.status === "failed").slice(0, 3);
  const scanning = active.some((o) => o.kind === "weights_scan");
  const disk = nodes.map((n) => n.telemetry).find((t) => t?.disk_total);

  return (
    <>
      <div className="panel">
        <h2 className="row" style={{ justifyContent: "space-between" }}>
          <span>{tr("Библиотека весов")} <span className="hint">{tr("каталоги под")} {lib?.roots.join(", ") ?? "…"} {tr("и кэш загрузок")} {lib?.cache_dir ?? ""}</span></span>
          {operator && !fetching && <button className="btn primary" onClick={() => setFetching(true)}>{tr("+ Скачать веса")}</button>}
        </h2>
        <div className="stats">
          <div className="stat"><div className="label">{tr("Всего на дисках")}</div><div className="val">{fmtBytes(total)}</div><div className="dim small">{entries.length} {tr("записей")}</div></div>
          <div className="stat"><div className="label">{tr("Не используются")}</div><div className="val">{fmtBytes(unusedB)}</div><div className="dim small">{unused.length} {tr("записей — можно удалить")}</div></div>
          {disk?.disk_total ? <div className="stat"><div className="label">{tr("Свободно на диске")}</div><div className="val">{fmtBytes(disk.disk_total - (disk.disk_used ?? 0))}</div><div className="dim small">{tr("из")} {fmtBytes(disk.disk_total)}</div></div> : null}
          <div className="stat"><div className="label">{tr("Опись")}</div><div className="val small">{lib?.scans.length ? lib.scans.map((s) => `${s.node_name}: ${fmtAgo(s.scanned_at_ms)}`).join(" · ") : tr("ещё не было")}</div>
            {operator && <button className="btn" style={{ marginTop: 6 }} disabled={scanning} onClick={() => act(() => api.scanWeights())}>{scanning ? tr("Обновляю…") : tr("Обновить")}</button>}
            {lib?.scans.some((s) => s.truncated) && <div className="warn small">{tr("записей больше 2000 — показана часть")}</div>}
          </div>
        </div>
        {(err || actionErr) && <div className="err">{err || actionErr}</div>}
        {active.filter((o) => o.kind !== "weights_scan").map((o) => {
          const f = (o.payload?.fetch ?? {}) as { repo?: string; url?: string; path?: string; file?: string };
          return (
            <div key={o.id} className="small" style={{ marginTop: 8 }}>
              <b>{o.kind === "weights_fetch" ? tr("Скачивание {0}", f.file ? `${f.repo}/${f.file}` : f.repo || f.url) : tr("Удаление {0}", o.payload?.path)}</b>
              <span className="dim"> — {o.result?.message ?? tr("в очереди")}</span>
              <div className="prog" style={{ maxWidth: 420 }}><div className="bar"><i style={{ width: `${o.result?.progress_pct ?? 0}%`, background: "var(--warn)" }} /></div></div>
            </div>
          );
        })}
        {recentFail.map((o) => <div key={o.id} className="err small">{o.kind === "weights_fetch" ? tr("Скачивание") : o.kind === "weights_delete" ? tr("Удаление") : tr("Опись")} {tr("не удалось:")} {o.error}</div>)}
      </div>

      <div className="panel">
        <div className="tabs small">
          {([["all", tr("Все ({0})", entries.length)], ["unused", tr("Не используются ({0})", unused.length)], ["cache", tr("Кэш загрузок")]] as [Filter, string][]).map(([k, l]) => (
            <button key={k} className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>{l}</button>
          ))}
        </div>
        <table>
          <thead><tr><th>{tr("Веса")}</th><th>{tr("Тип")}</th><th>{tr("Размер")}</th><th>{tr("Узел")}</th><th>{tr("Используют")}</th>{admin && <th />}</tr></thead>
          <tbody>
            {!shown.length && <tr><td colSpan={6} className="dim">{lib?.scans.length ? tr("Ничего нет.") : tr("Описи ещё нет — нажмите «Обновить».")}</td></tr>}
            {shown.map((e) => <Row key={e.node_id + e.path} e={e} roots={lib?.roots ?? []} admin={admin}
              onDelete={() => window.confirm(tr("Удалить с диска {0}:\n{1}\n({2})?", e.node_name, e.path, fmtBytes(e.size_bytes))) && act(() => api.deleteWeights(e.node_id, e.path))} />)}
          </tbody>
        </table>
      </div>

      {lib && <ComfyLibrary lib={lib} nodes={nodes.filter((n) => n.status === "online").map((n) => ({ id: n.id, name: n.name }))}
        user={user} onAuthLost={onAuthLost} act={act} />}

      {operator && fetching && <FetchPanel nodes={nodes.filter((n) => n.status === "online").map((n) => ({ id: n.id, name: n.name }))}
        onAuthLost={onAuthLost} onStarted={() => { setFetching(false); refresh(); }} onCancel={() => setFetching(false)} />}
      {operator && <TokensPanel user={user} onAuthLost={onAuthLost} />}
    </>
  );
}

function Row({ e, roots, admin, onDelete }: { e: WeightsEntry; roots: string[]; admin: boolean; onDelete: () => void }) {
  return (
    <tr>
      <td>
        <div>{e.repo ? <b>{e.repo}</b> : rel(e.path, roots)}{e.revision ? <span className="dim"> @{e.revision.length > 12 ? e.revision.slice(0, 10) : e.revision}</span> : null}</div>
        <div className="dim small"><code>{e.path}</code></div>
      </td>
      <td className="dim">{KIND[e.kind]}{e.format && e.format !== "other" && e.kind !== "gguf" ? ` · ${e.format}` : ""}
        {!e.complete && <div className="warn small">{e.size_bytes ? tr("недокачано") : tr("пустой каталог — файлов нет")}</div>}</td>
      <td>{fmtBytes(e.size_bytes)}</td>
      <td className="dim">{e.node_name}</td>
      <td>{e.used_by.length ? e.used_by.map((u) => <div key={u.id + u.role} className="small">{u.name} <span className="dim">({u.role})</span></div>)
        : <span className="dim">—</span>}</td>
      {admin && (
        <td><button className="btn danger" disabled={e.used_by.length > 0}
          title={e.used_by.length ? tr("используют: {0} — сначала удалите модели или смените им веса", [...new Set(e.used_by.map((u) => u.name))].join(", ")) : tr("удалить с диска узла")}
          onClick={onDelete}>{tr("Удалить")}</button></td>
      )}
    </tr>
  );
}

function FetchPanel({ nodes, onAuthLost, onStarted, onCancel }: { nodes: { id: string; name: string }[]; onAuthLost: () => void; onStarted: () => void; onCancel: () => void }) {
  const loadTokens = useCallback(() => api.hfTokens(), []);
  const { data: tokens } = usePoll<HfToken[]>(loadTokens, 60000, onAuthLost);
  const [src, setSrc] = useState<"hf" | "url">("hf");
  const [repo, setRepo] = useState("");
  const [revision, setRevision] = useState("main");
  const [mode, setMode] = useState<"snapshot" | "file">("snapshot");
  const [file, setFile] = useState("");
  const [token, setToken] = useState("");
  const [url, setUrl] = useState("");
  const [sha, setSha] = useState("");
  const [size, setSize] = useState("");
  const [node, setNode] = useState("");
  const [err, setErr] = useState("");
  const [ok, setOk] = useState("");
  const valid = src === "hf" ? /^[^/\s]+\/[^/\s]+$/.test(repo.trim()) && (mode === "snapshot" || !!file.trim()) : /^https?:\/\//.test(url.trim());

  async function go() {
    setErr(""); setOk("");
    const body: Record<string, unknown> = { source_kind: src, node_id: node || undefined,
      size_bytes: size.trim() ? Math.round(Number(size) * GiB) : undefined };
    if (src === "hf") body.hf = { repo: repo.trim(), revision: revision.trim() || "main", mode, file: mode === "file" ? file.trim() : undefined, token_name: token || undefined };
    else body.url = { url: url.trim(), sha256: sha.trim() || undefined };
    try {
      await api.fetchWeights(JSON.parse(JSON.stringify(body)));
      setOk(tr("Скачивание запущено: {0} — прогресс выше.", src === "hf" ? repo : url));
      onStarted();
    } catch (e) { setErr(errText(e)); }
  }

  return (
    <div className="panel">
      <h2>{tr("Скачать заранее")} <span className="hint">{tr("в кэш узла — модель с таким же источником потом стартует без ожидания загрузки")}</span></h2>
      <div className="tabs small">
        <button className={src === "hf" ? "on" : ""} onClick={() => setSrc("hf")}>Hugging Face</button>
        <button className={src === "url" ? "on" : ""} onClick={() => setSrc("url")}>URL</button>
      </div>
      <div className="grid">
        {src === "hf" ? <>
          <label>repo_id *<input value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="Qwen/Qwen3-0.6B" /></label>
          <label>revision<input value={revision} onChange={(e) => setRevision(e.target.value)} placeholder={tr("main или commit")} /></label>
          <label>{tr("Что качать")}
            <select value={mode} onChange={(e) => setMode(e.target.value as "snapshot" | "file")}>
              <option value="snapshot">{tr("весь репозиторий (safetensors)")}</option><option value="file">{tr("один файл (GGUF — со всеми шардами)")}</option>
            </select></label>
          {mode === "file" && <label>{tr("Файл *")}<input value={file} onChange={(e) => setFile(e.target.value)} placeholder="model-Q4_K_M.gguf" /></label>}
          <label>{tr("Токен HF")}
            <select value={token} onChange={(e) => setToken(e.target.value)}>
              <option value="">{tr("анонимно (публичная модель)")}</option>
              {tokens?.map((t) => <option key={t.id} value={t.name}>{t.name}</option>)}
            </select></label>
          <HfCheck repo={repo} revision={revision} token={token} mode={mode} file={file}
            onSize={setSize} onRevision={setRevision} onFile={setFile} />
        </> : <>
          <label style={{ gridColumn: "span 2" }}>{tr("URL файла *")}<input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…/model.gguf" /></label>
          <label>{tr("sha256 (проверка)")}<input value={sha} onChange={(e) => setSha(e.target.value)} placeholder={tr("64 hex, необязательно")} /></label>
        </>}
        <label>{tr("Размер, GiB")}<input value={size} onChange={(e) => setSize(e.target.value)} placeholder={src === "hf" ? tr("заполнит «Проверить»") : tr("для проверки места")} /></label>
        <label>{tr("Узел")}
          <select value={node} onChange={(e) => setNode(e.target.value)}>
            <option value="">{nodes[0] ? tr("{0} (первый онлайн)", nodes[0].name) : tr("нет узлов онлайн")}</option>
            {nodes.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
          </select></label>
      </div>
      <div className="row" style={{ marginTop: 10 }}>
        <button className="btn primary" disabled={!valid || !nodes.length} onClick={go}>{tr("Скачать")}</button>
        <button className="btn" onClick={onCancel}>{tr("Отмена")}</button>
        {!nodes.length && <span className="warn small">{tr("нет узлов онлайн")}</span>}
      </div>
      {ok && <div className="ok small">{ok}</div>}
      {err && <div className="err small">{err}</div>}
    </div>
  );
}
