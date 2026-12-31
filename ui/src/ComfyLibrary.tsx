// Модели ComfyUI в библиотеке весов: файлы <comfyui_models_dir>/<категория>/… на каждом узле, какие сохранённые
// workflows их используют, чего workflows не хватает на узле, скачать в нужную папку (HF / ссылка), удалить.
import { useCallback, useMemo, useState } from "react";
import { api, atLeast, fmtBytes, type ComfyModelRef, type HfToken, type User, type WeightsEntry, type WeightsLibrary } from "./api";
import { errText } from "./ModelForm";
import { usePoll } from "./usePoll";
import { tr } from "./i18n";

// стандартные папки ComfyUI (folder_paths.py); свои папки тоже показываются, если в них есть файлы
const CATEGORIES = ["checkpoints", "diffusion_models", "unet", "text_encoders", "clip", "clip_vision", "vae", "loras",
  "controlnet", "upscale_models", "latent_upscale_models", "embeddings", "audio_encoders", "model_patches",
  "style_models", "gligen", "hypernetworks", "photomaker", "vae_approx"];

type NodeRef = { id: string; name: string };

/** https://huggingface.co/<repo>/resolve/<rev>/<file> → источник HF (с токеном и проверкой sha256 из HF API). */
export function hfFromUrl(u: string): { repo: string; revision: string; file: string } | null {
  const m = /^https:\/\/huggingface\.co\/([^/]+\/[^/]+)\/(?:resolve|blob)\/([^/]+)\/([^?#]+)/.exec(u.trim());
  return m ? { repo: m[1], revision: decodeURIComponent(m[2]), file: decodeURIComponent(m[3]) } : null;
}

function sourceOf(ref: ComfyModelRef, node: string): Record<string, unknown> {
  const hf = hfFromUrl(ref.url);
  const comfy = { category: ref.directory, filename: ref.name };
  return hf ? { source_kind: "hf", node_id: node, comfy, hf: { repo: hf.repo, revision: hf.revision, file: hf.file } }
    : { source_kind: "url", node_id: node, comfy, url: { url: ref.url } };
}

export function ComfyLibrary({ lib, nodes, user, onAuthLost, act }: {
  lib: WeightsLibrary; nodes: NodeRef[]; user: User; onAuthLost: () => void; act: (f: () => Promise<unknown>) => Promise<void>;
}) {
  const operator = atLeast(user, "operator");
  const admin = atLeast(user, "admin");
  const dir = lib.comfy?.models_dir ?? "";
  const [editDir, setEditDir] = useState(false);
  const [dirVal, setDirVal] = useState("");
  const [node, setNode] = useState("");
  const [fetching, setFetching] = useState(false);

  const files = useMemo(() => lib.entries.filter((e) => e.kind === "comfy" && (!node || e.node_id === node)), [lib, node]);
  const workflows = (lib.comfy?.workflows ?? []).filter((w) => !node || w.node_id === node);
  const byCat = useMemo(() => {
    const m = new Map<string, WeightsEntry[]>();
    for (const e of files) m.set(e.category ?? "", [...(m.get(e.category ?? "") ?? []), e]);
    return [...m.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [files]);
  const total = files.reduce((s, e) => s + e.size_bytes, 0);
  const needy = workflows.filter((w) => w.missing.length || w.unknown.length);
  const fetchingNow = new Set((lib.operations ?? []).filter((o) => o.kind === "weights_fetch" && (o.status === "queued" || o.status === "running"))
    .map((o) => String((o.payload?.fetch as { path?: string } | undefined)?.path ?? "")));
  const name = (e: WeightsEntry) => dir && e.category ? e.path.slice(dir.length + e.category.length + 2) : e.path;
  const multi = nodes.length > 1 || new Set(files.map((e) => e.node_id)).size > 1;

  async function saveDir() {
    await act(() => api.setComfyDir(dirVal.trim()));
    setEditDir(false);
  }

  async function getMissing(refs: ComfyModelRef[], nodeId: string) {
    for (const r of refs) {
      if (fetchingNow.has(`${dir}/${r.directory}/${r.name}`)) continue;
      await act(() => api.fetchWeights(sourceOf(r, nodeId)));
    }
  }

  return (
    <>
      <div className="panel">
        <h2 className="row" style={{ justifyContent: "space-between" }}>
          <span>{tr("Модели ComfyUI")} <span className="hint">{dir ? <code>{dir}</code> : tr("каталог не задан")}</span>
            {admin && !editDir && <button className="btn" style={{ marginLeft: 8 }} onClick={() => { setDirVal(dir); setEditDir(true); }}>{dir ? tr("Изменить") : tr("Указать каталог")}</button>}
          </span>
          {operator && dir && !fetching && <button className="btn primary" onClick={() => setFetching(true)}>{tr("+ Скачать модель")}</button>}
        </h2>
        {editDir && (
          <div className="row" style={{ marginBottom: 10 }}>
            <input style={{ minWidth: 380 }} value={dirVal} onChange={(e) => setDirVal(e.target.value)} placeholder="/home/user/comfiUI/ComfyUI/models" />
            <button className="btn primary" onClick={saveDir}>{tr("Сохранить")}</button>
            <button className="btn" onClick={() => setEditDir(false)}>{tr("Отмена")}</button>
            <span className="dim small">{tr("папка models в установке ComfyUI — одинаковый путь на всех узлах; пусто — выключить")}</span>
          </div>
        )}
        {!dir && !editDir && <div className="dim small">{admin ? tr("Укажите папку models вашей установки ComfyUI — менеджер покажет модели по категориям, workflows и чего им не хватает.") : tr("Администратор ещё не указал каталог моделей ComfyUI.")}</div>}
        {dir && <>
          <div className="row small" style={{ marginBottom: 8 }}>
            <span className="dim">{tr("{0} файлов, {1}", files.length, fmtBytes(total))}</span>
            {multi && <select value={node} onChange={(e) => setNode(e.target.value)}>
              <option value="">{tr("все узлы")}</option>
              {[...new Map([...nodes, ...files.map((e) => ({ id: e.node_id, name: e.node_name }))].map((n) => [n.id, n])).values()]
                .map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
            </select>}
          </div>

          {needy.length > 0 && (
            <div className="panel" style={{ background: "var(--panel2)" }}>
              <b>{tr("Workflows, которым не хватает моделей")}</b>
              {needy.map((w) => (
                <div key={w.node_id + w.name} className="small" style={{ marginTop: 6 }}>
                  <div><code>{w.name}</code> <span className="dim">· {w.node_name}</span>
                    {operator && w.missing.some((m) => m.url) && <button className="btn" style={{ marginLeft: 8 }}
                      onClick={() => getMissing(w.missing.filter((m) => m.url), w.node_id)}>{tr("Скачать недостающие ({0})", w.missing.filter((m) => m.url).length)}</button>}
                  </div>
                  {w.missing.map((m) => <div key={m.directory + m.name} className="dim">— {m.directory}/{m.name}
                    {fetchingNow.has(`${dir}/${m.directory}/${m.name}`) && <span className="warn"> {tr("скачивается")}</span>}
                    {!m.url && <span className="warn"> {tr("ссылки нет")}</span>}</div>)}
                  {w.unknown.map((u) => <div key={u} className="dim">— {u} <span className="warn">{tr("не найден, в workflow нет ссылки")}</span></div>)}
                </div>
              ))}
            </div>
          )}

          <table>
            <thead><tr><th>{tr("Модель")}</th><th>{tr("Размер")}</th>{multi && <th>{tr("Узел")}</th>}<th>{tr("В workflows")}</th>{admin && <th />}</tr></thead>
            <tbody>
              {!files.length && <tr><td colSpan={5} className="dim">{lib.scans.length ? tr("Файлов моделей нет (или опись ещё не обновилась).") : tr("Описи ещё нет — нажмите «Обновить» выше.")}</td></tr>}
              {byCat.map(([cat, es]) => [
                <tr key={"c" + cat}><td colSpan={5}><b>{cat}</b> <span className="dim small">{es.length} · {fmtBytes(es.reduce((s, e) => s + e.size_bytes, 0))}</span></td></tr>,
                ...es.map((e) => (
                  <tr key={e.node_id + e.path}>
                    <td style={{ paddingLeft: 18 }}>{name(e)}</td>
                    <td>{fmtBytes(e.size_bytes)}</td>
                    {multi && <td className="dim">{e.node_name}</td>}
                    <td className="small">{e.used_in?.length ? e.used_in.map((w) => <div key={w}>{w}</div>) : <span className="dim">—</span>}</td>
                    {admin && <td><button className="btn danger" onClick={() => window.confirm(
                      (e.used_in?.length ? tr("Файл используют workflows: {0}.\n", e.used_in.join(", ")) : "") +
                      tr("Удалить с диска {0}:\n{1}\n({2})?", e.node_name, e.path, fmtBytes(e.size_bytes))) &&
                      act(() => api.deleteWeights(e.node_id, e.path))}>{tr("Удалить")}</button></td>}
                  </tr>
                )),
              ])}
            </tbody>
          </table>
        </>}
      </div>
      {operator && dir && fetching && <ComfyFetch nodes={nodes} cats={[...new Set([...CATEGORIES, ...byCat.map(([c]) => c)])].sort()}
        onAuthLost={onAuthLost} onDone={() => setFetching(false)} act={act} />}
    </>
  );
}

function ComfyFetch({ nodes, cats, onAuthLost, onDone, act }: {
  nodes: NodeRef[]; cats: string[]; onAuthLost: () => void; onDone: () => void; act: (f: () => Promise<unknown>) => Promise<void>;
}) {
  const loadTokens = useCallback(() => api.hfTokens(), []);
  const { data: tokens } = usePoll<HfToken[]>(loadTokens, 60000, onAuthLost);
  const [cat, setCat] = useState("diffusion_models");
  const [link, setLink] = useState("");
  const [repo, setRepo] = useState("");
  const [file, setFile] = useState("");
  const [filename, setFilename] = useState("");
  const [token, setToken] = useState("");
  const [node, setNode] = useState("");
  const [err, setErr] = useState("");
  const hf = hfFromUrl(link);
  const isUrl = /^https?:\/\//.test(link.trim()) && !hf;
  const valid = !!cat && (hf || isUrl || (/^[^/\s]+\/[^/\s]+$/.test(repo.trim()) && !!file.trim()));

  async function go() {
    setErr("");
    const comfy = { category: cat, filename: filename.trim() || undefined };
    const src = hf ?? (isUrl ? null : { repo: repo.trim(), revision: "main", file: file.trim() });
    const body = src ? { source_kind: "hf", node_id: node || undefined, comfy, hf: { ...src, token_name: token || undefined } }
      : { source_kind: "url", node_id: node || undefined, comfy, url: { url: link.trim(), token_name: token || undefined } };
    try {
      await api.fetchWeights(JSON.parse(JSON.stringify(body)));
      await act(async () => {});
      onDone();
    } catch (e) { setErr(errText(e)); }
  }

  return (
    <div className="panel">
      <h2>{tr("Скачать модель ComfyUI")} <span className="hint">{tr("прямо в папку категории на узле — ComfyUI увидит её без перезапуска")}</span></h2>
      <div className="grid">
        <label>{tr("Категория *")}
          <select value={cat} onChange={(e) => setCat(e.target.value)}>{cats.map((c) => <option key={c}>{c}</option>)}</select></label>
        <label style={{ gridColumn: "span 2" }}>{tr("Ссылка")}
          <input value={link} onChange={(e) => setLink(e.target.value)} placeholder="https://huggingface.co/…/resolve/main/…safetensors  ·  https://civitai.com/api/download/models/…" /></label>
        {!link.trim() && <>
          <label>{tr("или repo_id")}<input value={repo} onChange={(e) => setRepo(e.target.value)} placeholder="Comfy-Org/Wan_2.2_ComfyUI_Repackaged" /></label>
          <label>{tr("Файл в репозитории")}<input value={file} onChange={(e) => setFile(e.target.value)} placeholder="split_files/vae/wan2.2_vae.safetensors" /></label>
        </>}
        <label>{tr("Имя файла")}<input value={filename} onChange={(e) => setFilename(e.target.value)} placeholder={isUrl ? tr("обязательно для Civitai") : tr("как в источнике")} /></label>
        <label>{tr("Токен")}
          <select value={token} onChange={(e) => setToken(e.target.value)}>
            <option value="">{tr("без токена")}</option>
            {tokens?.map((t) => <option key={t.id} value={t.name}>{t.name}</option>)}
          </select></label>
        <label>{tr("Узел")}
          <select value={node} onChange={(e) => setNode(e.target.value)}>
            <option value="">{nodes[0] ? tr("{0} (первый онлайн)", nodes[0].name) : tr("нет узлов онлайн")}</option>
            {nodes.map((n) => <option key={n.id} value={n.id}>{n.name}</option>)}
          </select></label>
      </div>
      <div className="dim small" style={{ marginTop: 6 }}>{tr("Токен Civitai добавьте в «Токены» ниже с хостом civitai.com: он уходит только туда и только в заголовке запроса, не в ссылке.")}</div>
      <div className="row" style={{ marginTop: 10 }}>
        <button className="btn primary" disabled={!valid || !nodes.length} onClick={go}>{tr("Скачать")}</button>
        <button className="btn" onClick={onDone}>{tr("Отмена")}</button>
      </div>
      {err && <div className="err small">{err}</div>}
    </div>
  );
}
