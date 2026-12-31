import { useCallback, useState } from "react";
import { api, ApiError, atLeast, fmtAgo, fmtBytes, type EnvInstalling, type User } from "./api";
import { usePoll } from "./usePoll";
import { tr } from "./i18n";

const ACTIVE = ["queued", "loading", "serving"];
const COLORS = ["#58a6ff", "#d2a8ff", "#3fb950", "#f0b429", "#ff7b72", "#79c0ff"];

function AddEnv({ nodes, onAdd }: { nodes: { id: string; name: string }[]; onAdd: (engine: string, version: string, image: string, source: "pull" | "build", node_ids: string[]) => void }) {
  const [open, setOpen] = useState(false);
  const [engine, setEngine] = useState("llama.cpp");
  const [version, setVersion] = useState("");
  const [image, setImage] = useState("");
  const [source, setSource] = useState<"pull" | "build">("build");
  const [sel, setSel] = useState<string[]>([]);
  if (!open) return <button className="btn" onClick={() => setOpen(true)}>{tr("Добавить окружение")}</button>;
  const ok = /^[A-Za-z0-9._-]{1,64}$/.test(version) && /^[a-z0-9][a-z0-9._/:@-]{0,254}$/.test(image) && sel.length > 0;
  return (
    <div className="gwp">
      <div className="row">
        <select value={engine} onChange={(e) => setEngine(e.target.value)}><option>llama.cpp</option><option>vllm</option><option>comfyui</option></select>
        <input value={version} onChange={(e) => setVersion(e.target.value.trim().replace(/^(llama\.cpp|vllm|comfyui):/, ""))} placeholder={engine === "comfyui" ? tr("версия, напр. 0.9.2-gb10.1") : tr("версия, напр. b11905-gb10")} />
        <input value={image} onChange={(e) => { const v = e.target.value.trim(); setImage(v); const m = /comfyui|llamacpp|llama\.cpp|vllm/.exec(v.split("/").pop() ?? ""); if (m) setEngine(m[0] === "llamacpp" ? "llama.cpp" : m[0]); }} placeholder={engine === "comfyui" ? "dgx-kit/comfyui:0.9.2-gb10.1" : "dgx-kit/llamacpp:b11905-gb10"} style={{ minWidth: 300 }} />
        <select value={source} onChange={(e) => setSource(e.target.value as "pull" | "build")}>
          <option value="build">{tr("build — образ уже на узле")}</option><option value="pull">{tr("pull — из реестра")}</option>
        </select>
        {nodes.map((n) => <label key={n.id}><input type="checkbox" checked={sel.includes(n.id)}
          onChange={() => setSel(sel.includes(n.id) ? sel.filter((x) => x !== n.id) : [...sel, n.id])} /> {n.name}</label>)}
        {version && !/^[A-Za-z0-9._-]{1,64}$/.test(version) && <span className="dim">{tr("версия — без двоеточий и пробелов, напр. 0.29-gb10.1")}</span>}
        <button className="btn primary" disabled={!ok} onClick={() => { onAdd(engine, version, image, source, sel); setOpen(false); }}>{tr("Добавить и установить")}</button>
        <button className="btn" onClick={() => setOpen(false)}>{tr("Отмена")}</button>
      </div>
      <div className="dim small" style={{ marginTop: 4 }}>{engine === "comfyui"
        ? tr("ComfyUI: образ собирает scripts/spark/build-comfyui.sh на узле CP (он же печатает версию и тег); на другие узлы его скопирует «Установить».")
        : tr("build: образ собран на узле (scripts/spark/build-llamacpp.sh); на другие узлы его скопирует «Установить», если он есть на узле CP.")}</div>
    </div>
  );
}

const STALL_MS = 120_000;

/** Прогресс установки на узле: полоса, сообщение агента (слои/ГиБ/скорость), «обновлено N с назад», зависание. */
function Installing({ i, name, admin, onCancel }: { i: EnvInstalling; name: string; admin: boolean; onCancel: () => void }) {
  const last = i.progress_ms ?? i.started_at_ms;
  const stalled = Date.now() - last > STALL_MS;
  return (
    <div className="prog" style={{ maxWidth: 360 }}>
      <div className="row small" style={{ justifyContent: "space-between" }}>
        <span>{name}: {i.status === "queued" ? tr("в очереди (узел примет команду)") : `${i.progress_pct ?? 0}%`}</span>
        {admin && <button className="btn" style={{ padding: "0 6px" }} onClick={() => window.confirm(tr("Отменить установку на {0}?", name)) && onCancel()}>{tr("Отменить")}</button>}
      </div>
      <div className="bar"><i style={{ width: `${i.progress_pct ?? 0}%`, background: stalled ? "var(--bad)" : "var(--warn)" }} /></div>
      <span className="dim small" title={i.message}>{i.message ?? tr("ждём первый отчёт агента…")}</span>
      <span className={`small ${stalled ? "warn" : "dim"}`}>{tr("обновлено {0}", fmtAgo(last))}
        {stalled ? tr(" — нет движения больше 2 мин: похоже, зависло (сеть, реестр, диск); можно отменить и повторить") : ""}</span>
    </div>
  );
}

export function Engines({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  const load = useCallback(() => Promise.all([api.engines(), api.nodes(), api.models()]), []);
  const { data, err, refresh } = usePoll(load, 3000, onAuthLost);
  const [actionErr, setActionErr] = useState("");
  const admin = atLeast(user, "admin");
  const [engines, nodes, models] = data ?? [[], [], []];
  const online = nodes.filter((n) => n.status === "online");

  async function act(f: () => Promise<unknown>) {
    setActionErr("");
    try {
      await f();
      refresh();
    } catch (e) {
      const d = e instanceof ApiError ? e.details : undefined;
      setActionErr(e instanceof ApiError ? `${e.message}${d?.models ? `: ${(d.models as string[]).join(", ")}` : ""}` : String(e));
    }
  }

  // память по окружениям: бюджеты активных моделей (веса + KV + накладные движка) на фоне памяти узлов
  const total = nodes.reduce((s, n) => s + (n.telemetry?.memory_total ?? 0), 0);
  const used = nodes.reduce((s, n) => s + (n.telemetry?.memory_used ?? 0), 0);
  const byEnv = engines.map((e, i) => {
    const ms = models.filter((m) => m.engine === e.env_id && ACTIVE.includes(m.status));
    return { env: e.env_id, color: COLORS[i % COLORS.length], bytes: ms.reduce((s, m) => s + (m.budget_bytes ?? 0), 0), models: ms };
  }).filter((x) => x.bytes > 0);
  const managed = byEnv.reduce((s, x) => s + x.bytes, 0);
  const other = Math.max(0, used - managed);
  const pct = (b: number) => (total ? `${(b / total) * 100}%` : "0");

  return (
    <>
      <div className="panel">
        <h2>{tr("Память по окружениям")} <span className="hint">{tr("бюджеты работающих моделей (веса + KV + накладные движка) от общей памяти узлов")}</span></h2>
        {total ? (
          <>
            <div className="stackbar">
              {byEnv.map((x) => <i key={x.env} style={{ width: pct(x.bytes), background: x.color }} title={`${x.env}: ${fmtBytes(x.bytes)}`} />)}
              <i style={{ width: pct(other), background: "var(--other)" }} title={tr("система и прочее: {0}", fmtBytes(other))} />
            </div>
            <div className="legend small" style={{ flexWrap: "wrap" }}>
              {byEnv.map((x) => (
                <span key={x.env}><b className="sw" style={{ background: x.color }} />{x.env} — <b>{fmtBytes(x.bytes)}</b> ({x.models.map((m) => m.name).join(", ")})</span>
              ))}
              <span><b className="sw" style={{ background: "var(--other)" }} />{tr("система и прочее —")} {fmtBytes(other)}</span>
              <span>{tr("свободно —")} {fmtBytes(Math.max(0, total - used))} {tr("из")} {fmtBytes(total)}</span>
            </div>
          </>
        ) : <div className="dim">{tr("Нет телеметрии узлов.")}</div>}
      </div>

      <div className="panel">
        <h2>{tr("Движки")} <span className="hint">{tr("окружение = OCI-образ на engine:version; установка — pull, а локальная сборка копируется на узел с CP")}</span></h2>
        {err && <div className="err">{err}</div>}
        {actionErr && <div className="err">{actionErr}</div>}
        <table>
          <thead><tr><th>{tr("Окружение")}</th><th>{tr("Образ")}</th><th>{tr("Источник")}</th><th>{tr("Статус")}</th><th>{tr("Узлы")}</th><th>{tr("Модели")}</th>{admin && <th />}</tr></thead>
          <tbody>
            {engines.map((e) => {
              const ms = models.filter((m) => m.engine === e.env_id);
              const on = ms.filter((m) => ACTIVE.includes(m.status));
              return (
                <tr key={e.env_id}>
                  <td>{e.env_id}</td>
                  <td className="dim"><code>{e.image ?? "—"}</code></td>
                  <td className="dim">{e.source}</td>
                  <td>{e.status}</td>
                  <td>
                    {e.nodes?.map((id) => nodes.find((n) => n.id === id)?.name ?? id).join(", ") || (e.failed?.length ? "" : "—")}
                    {e.installing?.map((i) => <Installing key={i.operation_id} i={i} name={nodes.find((n) => n.id === i.node_id)?.name ?? i.node_id}
                      admin={admin} onCancel={() => act(() => api.cancelOperation(i.operation_id))} />)}
                    {e.failed?.map((f) => (
                      <div key={f.node_id} className="bad" title={f.error ?? ""}>
                        {tr("{0}: установка не удалась", nodes.find((n) => n.id === f.node_id)?.name ?? f.node_id)}
                        {f.error && <div className="dim small">{f.error.length > 160 ? f.error.slice(0, 160) + "…" : f.error}</div>}
                      </div>
                    ))}
                  </td>
                  <td>{ms.length ? <>{ms.length}{on.length ? <span className="dim"> ({on.length} {tr("работает)")}</span> : null}</> : <span className="dim">—</span>}</td>
                  {admin && (
                    <td className="row">
                      <button className="btn" disabled={!online.length || !e.image} onClick={() => act(() => api.installEngine(e.engine, e.version, online.map((n) => n.id)))}>{tr("Установить на онлайн-узлы")}</button>
                      {!e.nodes?.length && !ms.length && (
                        <button className="btn" title={tr("убрать окружение из каталога (на узлах его нет)")}
                          onClick={() => window.confirm(tr("Убрать окружение {0} из каталога?", e.env_id)) && act(() => api.forgetEngine(e.engine, e.version))}>{tr("Убрать из списка")}</button>
                      )}
                      {!!e.nodes?.length && (
                        <button className="btn danger" disabled={ms.length > 0}
                          title={ms.length ? tr("на окружении модели: {0} — смените им версию движка или удалите", ms.map((m) => m.name).join(", ")) : tr("удалить образ с узлов")}
                          onClick={() => window.confirm(tr("Удалить образ {0} с узлов?", e.image)) && act(async () => {
                            try { await api.uninstallEngine(e.engine, e.version); }
                            catch (err) {
                              const off = err instanceof ApiError && err.status === 409 ? (err.details?.node_ids as string[] | undefined) : undefined;
                              if (!off?.length) throw err;
                              const names = off.map((id) => nodes.find((n) => n.id === id)?.name ?? id).join(", ");
                              if (!window.confirm(tr("Узлы не в сети: {0}. Снять там отметку об окружении (образ на них останется, удалите его вручную: docker rmi {1}) и удалить на онлайн-узлах?", names, e.image ?? ""))) return;
                              await api.uninstallEngine(e.engine, e.version, true);
                            }
                          })}>{tr("Удалить")}</button>
                      )}
                    </td>
                  )}
                </tr>
              );
            })}
          </tbody>
        </table>
        {admin && <div style={{ marginTop: 10 }}><AddEnv nodes={online} onAdd={(en, v, img, src, ids) => act(() => api.installEngine(en, v, ids, { image: img, source: src }))} /></div>}
      </div>
    </>
  );
}
