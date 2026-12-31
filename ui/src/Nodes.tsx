import { useEffect, useState } from "react";
import { agentMismatch, api, ApiError, atLeast, fmtAgo, fmtBytes, type About, type Node, type PairingTicket, type User } from "./api";
import { usePoll } from "./usePoll";
import { locale, tr } from "./i18n";
import { NodeNetwork } from "./NodeNetwork";
import { UpdatePanel } from "./Updates";

export function Nodes({ user, onAuthLost }: { user: User; onAuthLost: () => void }) {
  const { data: nodes, err, refresh } = usePoll(api.nodes, 3000, onAuthLost);
  const [name, setName] = useState("");
  const [ticket, setTicket] = useState<(PairingTicket & { name: string; repair?: boolean }) | null>(null);
  const [actionErr, setActionErr] = useState("");
  const [adding, setAdding] = useState(false);
  const [net, setNet] = useState<{ id: string; name: string } | null>(null);
  const [about, setAbout] = useState<About | null>(null);
  useEffect(() => { api.about().then(setAbout).catch(() => {}); }, []);
  const admin = atLeast(user, "admin");

  async function add() {
    setActionErr("");
    try {
      setTicket({ ...(await api.createNode(name)), name });
      setName("");
      setAdding(false);
      refresh();
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : String(e));
    }
  }

  async function repair(id: string, n: string) {
    if (!window.confirm(tr("Переподключить узел {0}? Будет выдан новый код для того же узла (окружения, веса и история сохраняются); прежний сертификат агента перестанет приниматься.", n))) return;
    setActionErr("");
    try {
      setTicket({ ...(await api.repairNode(id)), name: n, repair: true });
      setAdding(false);
      refresh();
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : String(e));
    }
  }

  async function updateAgent(n: Node) {
    const to = n.agent_update!.version;
    if (!window.confirm(tr("Обновить агента на {0} до {1}? Агент перезапустится за несколько секунд, модели продолжат работать. Если новая версия не выйдет на связь за минуту, вернётся прежняя.", n.name, to))) return;
    setActionErr("");
    try {
      await api.updateAgent(n.id);
      refresh();
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : String(e));
    }
  }

  async function remove(id: string, n: string) {
    if (!window.confirm(tr("Удалить узел {0}? Агент будет отключён, повторное подключение — через новый код.", n))) return;
    setActionErr("");
    try {
      await api.deleteNode(id);
      refresh();
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : String(e));
    }
  }

  return (
    <>
      <div className="panel">
        <h2 className="row" style={{ justifyContent: "space-between" }}>
          <span>{tr("Узлы")} <span className="hint">{tr("до двух Spark, статус по heartbeat агента (5 с)")}</span></span>
          {admin && !adding && <button className="btn primary" onClick={() => { setAdding(true); setTicket(null); }}>{tr("+ Добавить узел")}</button>}
        </h2>
        {err && <div className="err">{err}</div>}
        <table>
          <thead>
            <tr><th>{tr("Узел")}</th><th>{tr("Статус")}</th><th>GPU</th><th>GPU / CPU</th><th>{tr("Темп. GPU / SoC")}</th><th>{tr("Память")}</th><th>{tr("Агент")}</th><th>{tr("Последний сигнал")}</th>{admin && <th />}</tr>
          </thead>
          <tbody>
            {nodes?.length === 0 && (
              <tr><td colSpan={9} className="dim">{tr("Узлов нет.")} {admin ? tr("Добавьте Spark кнопкой «+ Добавить узел».") : tr("Попросите администратора добавить узел.")}</td></tr>
            )}
            {nodes?.map((n) => (
              <tr key={n.id}>
                <td>{n.name}{n.is_cp && <span className="tag">CP</span>}{n.tags?.map((t) => <span key={t} className="tag">{t}</span>)}
                  {n.address && n.address !== "127.0.0.1" && <div className="dim">{n.address}</div>}</td>
                <td><span className={`dot ${n.status}`} />{n.paired_at_ms ? n.status : tr("ожидает join")}</td>
                <td>{n.gpu_capability ? `sm ${n.gpu_capability}` : "—"}<div className="dim">{n.driver_version}</div></td>
                <td>{n.telemetry?.gpu_utilization_percent !== undefined ? `${n.telemetry.gpu_utilization_percent.toFixed(0)} %` : "—"}
                  <div className="dim">{n.telemetry?.cpu_utilization_percent !== undefined ? `CPU ${n.telemetry.cpu_utilization_percent.toFixed(0)} %` : ""}{n.telemetry?.power_usage ? tr(" · {0} Вт", n.telemetry.power_usage.toFixed(0)) : ""}</div></td>
                <td>{n.telemetry ? `${n.telemetry.gpu_temperature?.toFixed(0) ?? "—"}° / ${n.telemetry.soc_temperature?.toFixed(0) ?? "—"}°` : "—"}</td>
                <td>{n.telemetry?.memory_used ? `${fmtBytes(n.telemetry.memory_used)} / ` : ""}{fmtBytes(n.telemetry?.memory_total ?? n.mem_total_bytes)}</td>
                <td>
                  {n.agent_version ?? "—"}
                  {agentMismatch(n.agent_version, about) && (
                    <span className="warn" title={tr("агент собран не из того коммита, что CP ({0}) — обновите агент на узле", about?.commit ?? "")}> ⚠</span>
                  )}
                  {n.agent_update && <AgentUpdateCell n={n} admin={admin} onUpdate={() => updateAgent(n)} />}
                </td>
                <td className="dim">{fmtAgo(n.last_seen_ms)}</td>
                {admin && <td className="nowrap">
                  {!n.is_cp && n.paired_at_ms && n.status === "offline" &&
                    <button className="btn" title={tr("агент был выключен дольше срока сертификата и сам не подключается")} onClick={() => repair(n.id, n.name)}>{tr("Переподключить")}</button>}{" "}
                  {n.status === "online" && <button className="btn" title={tr("IP-адреса и Wi-Fi узла")} onClick={() => setNet({ id: n.id, name: n.name })}>{tr("Сеть")}</button>}{" "}
                  <button className="btn danger" onClick={() => remove(n.id, n.name)}>{tr("Удалить")}</button></td>}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {admin && net && <NodeNetwork key={net.id} nodeId={net.id} name={net.name} onClose={() => setNet(null)} />}

      {admin && (adding || ticket || actionErr) && (
        <div className="panel">
          <h2>{ticket?.repair ? tr("Переподключить узел") : tr("Добавить узел")}</h2>
          {adding && <div className="row">
            <input placeholder={tr("имя, напр. spark-1")} value={name} pattern="[A-Za-z0-9._-]{1,64}" onChange={(e) => setName(e.target.value)} />
            <button className="btn primary" disabled={!/^[A-Za-z0-9._-]{1,64}$/.test(name)} onClick={add}>{tr("Получить код")}</button>
            <button className="btn" onClick={() => setAdding(false)}>{tr("Отмена")}</button>
          </div>}
          {actionErr && <div className="err">{actionErr}</div>}
          {ticket && (
            <div style={{ marginTop: 14 }}>
              <div className="dim">
                {tr("Код для")} <b>{ticket.name}</b> {tr("одноразовый, действует до")} {new Date(ticket.expires_ms).toLocaleTimeString(locale())}{tr(". Выполните на новом узле из распакованного пакета (адрес — этого CP на прямом линке, например 10.10.10.1):")}
              </div>
              <pre>{tr("bash install.sh --join <адрес CP> --code")} {ticket.pairing_code}{ticket.repair ? " --dir <" + tr("каталог агента, напр. ~/dgx-node") + ">" : ""}</pre>
              {ticket.repair && <div className="dim small">{tr("или прямо агентом:")}<pre>{"<dir>/agent/dist/dgx-agent join --force --state-dir <dir>/agent-state --cp http://<CP>:8080 --grpc <CP>:18443 --insecure-bootstrap --code " + ticket.pairing_code + "\nsystemctl --user restart dgx-agent"}</pre></div>}
              <button className="btn" onClick={() => setTicket(null)}>{tr("Готово")}</button>
            </div>
          )}
        </div>
      )}

      {admin && <UpdatePanel />}
    </>
  );
}

/** Под версией агента: кнопка обновления, ход, причина неудачи или почему обновить отсюда нельзя. */
function AgentUpdateCell({ n, admin, onUpdate }: { n: Node; admin: boolean; onUpdate: () => void }) {
  const u = n.agent_update!;
  if (u.running) {
    return <div className="small" role="status">
      <div className="dim">{tr("обновление до {0}", u.version)}: {tr(u.running.message ?? "ожидание агента")}</div>
      <div className="bar"><i style={{ width: `${Math.max(3, u.running.progress_pct ?? 0)}%`, background: "var(--warn)" }} /></div>
    </div>;
  }
  return <div className="small">
    {u.error && <div className="err">{tr("Не обновлён:")} {u.error}</div>}
    {admin && u.can && <button className="btn" onClick={onUpdate}>{u.error ? tr("Повторить обновление") : tr("Обновить до {0}", u.version)}</button>}
    {!u.can && n.status !== "offline" && <div className="dim">{u.note
      ? <>{tr("Есть {0}, но отсюда не обновить:", u.version)} {tr(u.note)}</>
      : tr("Есть {0}. Эту версию агента нужно один раз обновить вручную, дальше — кнопкой здесь.", u.version)}</div>}
  </div>;
}
