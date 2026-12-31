// Новая версия менеджера: полоса под шапкой (администратору, скрывается до следующей версии) и панель на «Узлах».
import { useEffect, useState } from "react";
import { api, ApiError, fmtAgo, type Updates } from "./api";
import { tr } from "./i18n";

const HIDDEN = "dgx.update.hidden";

function Notes({ u }: { u: Updates }) {
  const l = u.latest!;
  return (
    <>
      {l.notes && <details className="notes"><summary>{tr("Что нового")}</summary><pre>{l.notes}</pre></details>}
      <a href={l.url} target="_blank" rel="noreferrer">{tr("Страница выпуска")} ↗</a>
    </>
  );
}

export function UpdateNotice() {
  const [u, setU] = useState<Updates | null>(null);
  const [hidden, setHidden] = useState(() => localStorage.getItem(HIDDEN));
  useEffect(() => { api.updates().then(setU).catch(() => {}); }, []);
  if (!u?.available || !u.latest || hidden === u.latest.version) return null;
  const v = u.latest.version;
  return (
    <div className="update-notice" role="status">
      <b>{tr("Вышла версия {0}", v)}</b> <span className="dim">{tr("установлена {0}", u.current)}</span>
      <Notes u={u} />
      <button className="btn" onClick={() => { localStorage.setItem(HIDDEN, v); setHidden(v); }}>{tr("Скрыть")}</button>
    </div>
  );
}

export function UpdatePanel() {
  const [u, setU] = useState<Updates | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const run = (p: Promise<Updates>) => {
    setBusy(true); setErr("");
    p.then(setU).catch((e) => setErr(e instanceof ApiError ? e.message : String(e))).finally(() => setBusy(false));
  };
  useEffect(() => { run(api.updates()); }, []);
  if (!u) return err ? <div className="panel"><div className="err">{err}</div></div> : null;
  return (
    <div className="panel">
      <h2>{tr("Версия менеджера")} <span className="hint">{tr("установлена {0}", u.current)}</span></h2>
      <div className="row">
        <span>{u.available && u.latest ? <b>{tr("Вышла версия {0}", u.latest.version)}</b>
          : u.latest ? tr("Новее версии нет.") : tr("Проверки ещё не было.")}</span>
        {u.checked_at_ms && <span className="dim">{tr("проверено")} {fmtAgo(u.checked_at_ms)}</span>}
        <button className="btn" disabled={busy || u.locked} onClick={() => run(api.checkUpdates())}>{tr("Проверить сейчас")}</button>
        <label><input type="checkbox" checked={u.enabled} disabled={busy || u.locked}
          onChange={(e) => run(api.setUpdateCheck(e.target.checked))} /> {tr("проверять раз в сутки")}</label>
      </div>
      {u.available && u.latest && <div style={{ marginTop: 8 }}><Notes u={u} />
        {!u.latest.package && <div className="dim small">{tr("Подписанного пакета в этом выпуске пока нет.")}</div>}</div>}
      {(err || u.error) && <div className="err">{tr("Проверка не удалась:")} {err || u.error}</div>}
      <div className="dim small" style={{ marginTop: 8 }}>{u.locked
        ? tr("Проверка выключена на узле: DGX_UPDATE_CHECK=0 в cp.local.env.")
        : tr("Менеджер спрашивает у GitHub номер последнего выпуска. GitHub видит только адрес запроса; само ничего не ставится.")}</div>
    </div>
  );
}
