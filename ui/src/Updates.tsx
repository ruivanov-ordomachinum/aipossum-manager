// Новая версия менеджера: полоса под шапкой (администратору, скрывается до следующей версии) и панель на «Узлах»
// с обновлением кнопкой. Во время установки менеджер перезапускается: ошибки опроса — не ошибка, а ожидание.
import { useEffect, useRef, useState } from "react";
import { api, ApiError, fmtAgo, type ManagerInstall, type Updates } from "./api";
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

export function UpdateNotice({ onOpen }: { onOpen: () => void }) {
  const [u, setU] = useState<Updates | null>(null);
  const [hidden, setHidden] = useState(() => localStorage.getItem(HIDDEN));
  useEffect(() => { api.updates().then(setU).catch(() => {}); }, []);
  if (!u?.available || !u.latest || hidden === u.latest.version) return null;
  const v = u.latest.version;
  return (
    <div className="update-notice" role="status">
      <b>{tr("Вышла версия {0}", v)}</b> <span className="dim">{tr("установлена {0}", u.current)}</span>
      <Notes u={u} />
      <button className="btn" onClick={onOpen}>{tr("Как обновить")}</button>
      <button className="btn" onClick={() => { localStorage.setItem(HIDDEN, v); setHidden(v); }}>{tr("Скрыть")}</button>
    </div>
  );
}

const PREPARING = ["downloading", "verifying", "unpacking"], RUNNING = ["starting", "installing", "rolling_back"];
const active = (i?: ManagerInstall) => !!i?.phase && [...PREPARING, ...RUNNING].includes(i.phase);
const errText = (e: unknown) => e instanceof ApiError || e instanceof Error ? e.message : String(e);

/** Шаги install.sh (он говорит по-английски) → язык страницы; полноту проверяет scripts/i18n.py. */
const installSteps = (): Record<string, string> => ({
  "node checks": tr("проверки узла"),
  "service images": tr("образы служб"),
  "program files": tr("файлы программы"),
  "manager (from the package, offline)": tr("менеджер (из пакета, без сети)"),
  "configuration": tr("конфигурация"),
  "gateway: own database and master key (created here, never shown)": tr("шлюз: своя база и master key"),
  "administrator": tr("администратор"),
  "systemd --user services": tr("сервисы менеджера и агента"),
  "joining the agent": tr("сопряжение агента"),
  "final check": tr("итоговая проверка"),
});

function phaseText(i: ManagerInstall): string {
  switch (i.phase) {
    case "downloading": return tr("скачивание пакета");
    case "verifying": return tr("проверка подписи");
    case "unpacking": return tr("распаковка");
    case "rolling_back": return tr("новая версия не заработала — возвращается прежняя");
    default: return i.step ? installSteps()[i.step] ?? i.step : tr("подготовка");
  }
}

/** Идущее или последнее обновление: ход, вопрос про шлюз, итог. */
function Progress({ i, waiting, run }: { i: ManagerInstall; waiting: boolean; run: (p: Promise<Updates>) => void }) {
  if (active(i)) {
    return <div role="status" style={{ marginTop: 10, maxWidth: 560 }}>
      <div className="row"><span><b>{i.to ? tr("Обновление до {0}", i.to) : tr("Обновление")}</b>: {phaseText(i)}{i.progress_pct != null && ` · ${i.progress_pct}%`}</span>
        {PREPARING.includes(i.phase!) && <button className="btn" onClick={() => run(api.cancelUpdate())}>{tr("Отменить")}</button>}</div>
      <div className={`bar${i.progress_pct == null ? " busy" : ""}`}><i style={{ width: `${i.progress_pct ?? 100}%`, background: "var(--warn)" }} /></div>
      {RUNNING.includes(i.phase!) && <div className="dim small">{waiting
        ? tr("Менеджер перезапускается — страница ждёт и обновится сама.") : tr("Не выключайте узел.")}{" "}
        {i.restart_gateway ? tr("Модели работают.") : tr("Модели и шлюз работают.")}</div>}
    </div>;
  }
  if (i.phase === "confirm") {
    return <div role="alert" style={{ marginTop: 10 }}>
      <b>{tr("Версия {0} готова к установке, но ей нужно перезапустить шлюз.", i.to)}</b>
      <div className="dim">{tr("Клиенты шлюза отключатся примерно на минуту, идущие ответы прервутся. Модели продолжат работать.")}</div>
      <div className="row" style={{ marginTop: 8 }}>
        <button className="btn primary" onClick={() => run(api.installUpdate({ restart_gateway: true }))}>{tr("Обновить и перезапустить шлюз")}</button>
        <button className="btn" onClick={() => run(api.cancelUpdate())}>{tr("Не сейчас")}</button>
      </div>
    </div>;
  }
  const when = i.finished_at_ms ? ` (${fmtAgo(i.finished_at_ms)})` : "";
  if (i.phase === "done") return <div role="status" style={{ marginTop: 10 }}>✓ {tr("Менеджер обновлён с {0} до {1}", i.from, i.to)}{when}. {tr("Агентов других узлов обновите в таблице выше.")}</div>;
  if (i.phase === "rolled_back") return <div className="err" style={{ marginTop: 10 }}>{tr("Версия {0} не заработала, работает прежняя {1}", i.to, i.from)}{when}: {i.error}</div>;
  if (i.phase === "failed") return <div className="err" style={{ marginTop: 10 }}>{tr("Обновление не удалось")}{when}: {i.error}</div>;
  return null;
}

export function UpdatePanel() {
  const [u, setU] = useState<Updates | null>(null);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);
  const [waiting, setWaiting] = useState(false);            // менеджер не отвечает — идёт перезапуск
  const [sending, setSending] = useState<{ name: string; pct: number } | null>(null);
  const picker = useRef<HTMLInputElement>(null);
  const run = (p: Promise<Updates>) => {
    setBusy(true); setErr("");
    p.then(setU).catch((e) => setErr(errText(e))).finally(() => setBusy(false));
  };
  useEffect(() => { run(api.updates()); }, []);
  const going = active(u?.install);
  useEffect(() => {
    if (!going) return;
    const t = setInterval(() => {
      api.updates().then((n) => {
        setWaiting(false);
        // новая версия — новый код страницы: перечитать её целиком
        if (n.install.phase === "done") { sessionStorage.setItem("dgx.page", "nodes"); location.reload(); } else setU(n);
      }).catch(() => setWaiting(true));
    }, 2000);
    return () => clearInterval(t);
  }, [going]);

  const ask = (to: string) => confirm(tr("Обновить менеджер до {0}? Он будет недоступен минуту-две; модели и шлюз продолжат работать. Если новая версия не заработает, вернётся прежняя.", to));
  const fromFiles = async (list: FileList | null) => {
    const files = [...(list ?? [])];
    if (picker.current) picker.current.value = "";
    if (!files.length) return;
    const tar = files.find((f) => f.name.endsWith(".tar"));
    const parts = tar && [".sha256", ".sha256.sig"].map((t) => files.find((f) => f.name === tar.name + t));
    if (!tar || !parts || parts.some((p) => !p)) {
      setErr(tr("Выберите сразу три файла со страницы выпуска: пакет .tar, его .sha256 и .sha256.sig."));
      return;
    }
    if (!ask(tar.name.match(/\d+\.\d+\.\d+/)?.[0] ?? tar.name)) return;
    setErr("");
    try {
      for (const f of [...(parts as File[]), tar]) {
        setSending({ name: f.name, pct: 0 });
        await api.uploadUpdate(f, (pct) => setSending({ name: f.name, pct }));
      }
      run(api.installUpdate({ file: tar.name }));
    } catch (e) { setErr(errText(e)); } finally { setSending(null); }
  };

  if (!u) return err ? <div className="panel"><div className="err">{err}</div></div> : null;
  const i = u.install, idle = !going && !sending && i.phase !== "confirm";
  return (
    <div className="panel">
      <h2>{tr("Версия менеджера")} <span className="hint">{tr("установлена {0}", u.current)}</span></h2>
      <div className="row">
        <span>{u.available && u.latest ? <b>{tr("Вышла версия {0}", u.latest.version)}</b>
          : u.latest ? tr("Новее версии нет.") : tr("Проверки ещё не было.")}</span>
        {u.checked_at_ms && <span className="dim">{tr("проверено")} {fmtAgo(u.checked_at_ms)}</span>}
        {i.supported && idle && u.available && u.latest?.package && !u.locked &&
          <button className="btn primary" disabled={busy} onClick={() => ask(u.latest!.version) && run(api.installUpdate({}))}>{tr("Обновить до {0}", u.latest.version)}</button>}
        {i.supported && idle && <button className="btn" disabled={busy} title={tr("для узла без интернета: пакет .tar, его .sha256 и .sha256.sig со страницы выпуска")}
          onClick={() => picker.current?.click()}>{tr("Обновить из файла…")}</button>}
        <input ref={picker} type="file" multiple hidden accept=".tar,.sha256,.sig" onChange={(e) => fromFiles(e.target.files)} />
        <button className="btn" disabled={busy || u.locked || going} onClick={() => run(api.checkUpdates())}>{tr("Проверить сейчас")}</button>
        <label><input type="checkbox" checked={u.enabled} disabled={busy || u.locked}
          onChange={(e) => run(api.setUpdateCheck(e.target.checked))} /> {tr("проверять раз в сутки")}</label>
      </div>
      {sending && <div role="status" style={{ marginTop: 10, maxWidth: 560 }}>{tr("Загрузка на узел:")} {sending.name} · {sending.pct}%
        <div className="bar"><i style={{ width: `${sending.pct}%`, background: "var(--warn)" }} /></div></div>}
      <Progress i={i} waiting={waiting} run={run} />
      {u.available && u.latest && <div style={{ marginTop: 8 }}><Notes u={u} />
        {!u.latest.package && <div className="dim small">{tr("Подписанного пакета в этом выпуске пока нет.")}</div>}</div>}
      {i.reason && <div className="dim small" style={{ marginTop: 8 }}>{tr("Кнопкой не обновить:")} {i.reason}</div>}
      {err && <div className="err">{err}</div>}
      {u.error && <div className="err">{tr("Проверка не удалась:")} {u.error}</div>}
      <div className="dim small" style={{ marginTop: 8 }}>{u.locked
        ? tr("Проверка выключена на узле: DGX_UPDATE_CHECK=0 в cp.local.env.")
        : tr("Менеджер спрашивает у GitHub номер последнего выпуска. GitHub видит только адрес запроса; само ничего не ставится.")}</div>
    </div>
  );
}
