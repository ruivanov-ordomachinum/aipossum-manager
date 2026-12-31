import { useEffect, useState } from "react";
import { api, ApiError, type NetIface, type NetApplied, type WifiNet } from "./api";
import { tr } from "./i18n";

const msg = (e: unknown) => (e instanceof ApiError ? e.message : String(e));

// Сеть узла: интерфейсы, Wi-Fi, IPv4. Каждое изменение — с откатом NetworkManager: без «Оставить» за rollback_s
// узел сам вернёт прежние настройки (связь, потерянная из-за ошибки, восстановится).
export function NodeNetwork({ nodeId, name, onClose }: { nodeId: string; name: string; onClose: () => void }) {
  const [ifs, setIfs] = useState<NetIface[] | null>(null);
  const [writable, setWritable] = useState(false);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [applied, setApplied] = useState<(NetApplied & { until: number }) | null>(null);
  const [left, setLeft] = useState(0);
  const [edit, setEdit] = useState<string>("");          // device в форме IPv4
  const [wifiDev, setWifiDev] = useState<string>("");    // device в форме Wi-Fi
  const [nets, setNets] = useState<WifiNet[] | null>(null);
  const [ssid, setSsid] = useState("");
  const [pw, setPw] = useState("");
  const [method, setMethod] = useState<"auto" | "manual">("auto");
  const [addr, setAddr] = useState("");
  const [gw, setGw] = useState("");
  const [dns, setDns] = useState("");
  const [force, setForce] = useState(false);

  async function load() {
    setErr("");
    try {
      const r = await api.network(nodeId);
      setIfs(r.interfaces);
      setWritable(r.writable);
    } catch (e) {
      setErr(msg(e));
    }
  }
  useEffect(() => { load(); }, [nodeId]);  // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!applied) return;
    const t = setInterval(() => {
      const s = Math.max(0, Math.round((applied.until - Date.now()) / 1000));
      setLeft(s);
      if (s === 0) { setApplied(null); load(); }
    }, 500);
    return () => clearInterval(t);
  }, [applied]);  // eslint-disable-line react-hooks/exhaustive-deps

  async function run<T>(label: string, f: () => Promise<T>): Promise<T | undefined> {
    setErr(""); setBusy(label);
    try { return await f(); } catch (e) { setErr(msg(e)); return undefined; } finally { setBusy(""); }
  }

  function started(r: NetApplied | undefined) {
    if (!r) return;
    setApplied({ ...r, until: Date.now() + r.rollback_s * 1000 });
    setEdit(""); setWifiDev(""); setPw(""); setForce(false);
    load();
  }

  const openIpv4 = (i: NetIface) => {
    setEdit(i.device); setWifiDev(""); setForce(false);
    setMethod(i.method === "manual" ? "manual" : "auto");
    setAddr(i.addresses?.[0] ?? ""); setGw(i.gateway ?? ""); setDns((i.dns ?? []).join(", "));
  };
  const lockedText = (l?: string) => l === "link" ? tr("прямой линк между узлами — не меняется")
    : l === "cp" ? tr("через него агент связан с CP") : "";
  const needsForce = (dev: string) => ifs?.find((i) => i.device === dev)?.locked === "cp";

  return (
    <div className="panel">
      <h2 className="row" style={{ justifyContent: "space-between" }}>
        <span>{tr("Сеть узла")} {name} <span className="hint">{tr("NetworkManager; изменения — с автоматическим откатом")}</span></span>
        <span className="row">
          <button className="btn" disabled={!!busy} onClick={load}>{tr("Обновить")}</button>
          <button className="btn" onClick={onClose}>{tr("Закрыть")}</button>
        </span>
      </h2>
      {!writable && ifs && <div className="warn">{tr("Только просмотр: у агента нет права менять сеть. Один раз на узле:")} <code>bash ~/dgx/scripts/network-admin.sh on</code> <span className="dim">({tr("каталог установки: ~/dgx, ~/dgx-stage1 или ~/dgx-node")})</span></div>}
      {applied && (
        <div className="panel" style={{ borderColor: "var(--warn)" }}>
          <b>{tr("Изменение применено.")}</b> {tr("Если связь с узлом есть и всё работает — оставьте его. Иначе через {0} с узел сам вернёт прежние настройки.", left)}
          {applied.interface?.addresses?.length ? <div className="dim">{applied.interface.device}: {applied.interface.addresses.join(", ")}</div> : null}
          <div className="row" style={{ marginTop: 8 }}>
            <button className="btn primary" disabled={!!busy} onClick={async () => {
              if (await run("confirm", () => api.networkConfirm(nodeId, applied.checkpoint))) { setApplied(null); load(); }
            }}>{tr("Оставить")}</button>
            <button className="btn" disabled={!!busy} onClick={async () => {
              await run("rollback", () => api.networkRollback(nodeId, applied.checkpoint)); setApplied(null); load();
            }}>{tr("Откатить сейчас")}</button>
          </div>
        </div>
      )}
      {err && <div className="err">{err}</div>}
      {!ifs && !err && <div className="dim">{tr("Загрузка…")}</div>}
      {ifs && (
        <table>
          <thead><tr><th>{tr("Интерфейс")}</th><th>{tr("Тип")}</th><th>{tr("Состояние")}</th><th>{tr("Соединение")}</th><th>IPv4</th><th>{tr("Шлюз / DNS")}</th><th /></tr></thead>
          <tbody>
            {ifs.map((i) => (
              <tr key={i.device}>
                <td>{i.device}<div className="dim small">{i.hwaddr}</div></td>
                <td>{i.type === "wifi" ? "Wi-Fi" : "Ethernet"}</td>
                <td>{i.state}</td>
                <td>{i.connection || "—"}{i.ssid && i.ssid !== i.connection ? <div className="dim">{i.ssid}</div> : null}</td>
                <td>{(i.addresses ?? []).join(", ") || "—"}<div className="dim">{i.method === "manual" ? tr("статический") : i.method === "auto" ? "DHCP" : ""}</div></td>
                <td>{i.gateway || "—"}<div className="dim">{(i.dns ?? []).join(", ")}</div></td>
                <td className="nowrap">
                  {i.locked === "link" ? <span className="dim">{lockedText(i.locked)}</span> : writable && <>
                    {i.type === "wifi" && <button className="btn" disabled={!!busy || !!applied} onClick={async () => {
                      setWifiDev(i.device); setEdit(""); setSsid(""); setPw(""); setNets(null); setForce(false);
                      const r = await run("scan", () => api.wifiScan(nodeId, i.device)); if (r) setNets(r.networks);
                    }}>{tr("Сеть Wi-Fi…")}</button>}{" "}
                    {i.connection && <button className="btn" disabled={!!busy || !!applied} onClick={() => openIpv4(i)}>IPv4…</button>}
                    {i.locked && <div className="warn small">{lockedText(i.locked)}</div>}
                  </>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {wifiDev && (
        <div className="panel">
          <h3>{tr("Wi-Fi на")} {wifiDev}</h3>
          {busy === "scan" && <div className="dim">{tr("Поиск сетей…")}</div>}
          {nets && <div className="row" style={{ flexWrap: "wrap", gap: 6 }}>
            {nets.slice(0, 20).map((n) => (
              <button key={n.ssid} className={"btn" + (ssid === n.ssid ? " primary" : "")} onClick={() => setSsid(n.ssid)}>
                {n.in_use ? "● " : ""}{n.ssid} <span className="dim">{n.signal}%{n.security ? " 🔒" : ""}</span>
              </button>
            ))}
          </div>}
          <div className="row" style={{ marginTop: 8 }}>
            <input placeholder="SSID" value={ssid} maxLength={32} onChange={(e) => setSsid(e.target.value)} />
            <input type="password" style={{ minWidth: 300 }} placeholder={tr("пароль (8–63 символа; пусто — сохранённый или открытая сеть)")} value={pw} autoComplete="new-password"
              onChange={(e) => setPw(e.target.value)} />
            <button className="btn primary" disabled={!!busy || !ssid || (pw !== "" && (pw.length < 8 || pw.length > 63)) || (needsForce(wifiDev) && !force)}
              onClick={async () => started(await run("wifi", () => api.wifiConnect(nodeId, { device: wifiDev, ssid, password: pw || undefined, force })))}>
              {busy === "wifi" ? tr("Подключение…") : tr("Подключить")}</button>
            <button className="btn" onClick={() => setWifiDev("")}>{tr("Отмена")}</button>
          </div>
          {needsForce(wifiDev) && <ForceBox force={force} setForce={setForce} />}
          <div className="dim small">{tr("Пароль уходит на узел и хранится только в NetworkManager (0600); в реестр и журналы не пишется.")}</div>
        </div>
      )}

      {edit && (
        <div className="panel">
          <h3>IPv4 {tr("на")} {edit}</h3>
          <div className="row">
            <select value={method} onChange={(e) => setMethod(e.target.value as "auto" | "manual")}>
              <option value="auto">DHCP</option>
              <option value="manual">{tr("статический")}</option>
            </select>
            {method === "manual" && <>
              <input placeholder={tr("адрес/маска, 192.168.1.150/24")} value={addr} onChange={(e) => setAddr(e.target.value)} />
              <input placeholder={tr("шлюз")} value={gw} onChange={(e) => setGw(e.target.value)} />
              <input placeholder="DNS" value={dns} onChange={(e) => setDns(e.target.value)} />
            </>}
            <button className="btn primary" disabled={!!busy || (method === "manual" && !/^\d+\.\d+\.\d+\.\d+\/\d+$/.test(addr)) || (needsForce(edit) && !force)}
              onClick={async () => started(await run("ipv4", () => api.setIpv4(nodeId, {
                device: edit, method, address: method === "manual" ? addr : undefined, gateway: method === "manual" ? gw || undefined : undefined,
                dns: method === "manual" ? dns.split(/[\s,]+/).filter(Boolean) : [], force }))) }>
              {busy === "ipv4" ? tr("Применение…") : tr("Применить")}</button>
            <button className="btn" onClick={() => setEdit("")}>{tr("Отмена")}</button>
          </div>
          {needsForce(edit) && <ForceBox force={force} setForce={setForce} />}
          <div className="dim small">{tr("Если меняете адрес, через который открыт этот браузер, откройте UI по новому адресу и нажмите «Оставить» до конца отсчёта — иначе узел вернёт прежний адрес.")}</div>
        </div>
      )}
    </div>
  );
}

function ForceBox({ force, setForce }: { force: boolean; setForce: (v: boolean) => void }) {
  return (
    <label className="warn small" style={{ display: "block", marginTop: 6 }}>
      <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />{" "}
      {tr("Понимаю: через этот интерфейс агент связан с CP — связь может пропасть до отката")}
    </label>
  );
}
