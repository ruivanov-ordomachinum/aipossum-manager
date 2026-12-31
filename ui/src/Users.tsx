import { useState } from "react";
import { api, ApiError, fmtAgo, type Role, type User } from "./api";
import { usePoll } from "./usePoll";
import { tr } from "./i18n";

const ROLES: Role[] = ["viewer", "operator", "admin"];

export function Users({ me, onAuthLost }: { me: User; onAuthLost: () => void }) {
  const { data: users, err, refresh } = usePoll(api.users, 15000, onAuthLost);
  const [form, setForm] = useState({ username: "", password: "", role: "viewer" as Role });
  const [actionErr, setActionErr] = useState("");
  const [adding, setAdding] = useState(false);

  async function act(f: () => Promise<unknown>) {
    setActionErr("");
    try {
      await f();
      refresh();
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : String(e));
    }
  }

  return (
    <>
      <div className="panel">
        <h2 className="row" style={{ justifyContent: "space-between" }}>
          <span>{tr("Пользователи")} <span className="hint">{tr("локальные учётные записи; Keycloak — позже")}</span></span>
          {!adding && <button className="btn primary" onClick={() => setAdding(true)}>{tr("+ Добавить пользователя")}</button>}
        </h2>
        {err && <div className="err">{err}</div>}
        {actionErr && <div className="err">{actionErr}</div>}
        <table>
          <thead><tr><th>{tr("Логин")}</th><th>{tr("Роль")}</th><th>{tr("Источник")}</th><th>{tr("Последний вход")}</th><th /></tr></thead>
          <tbody>
            {users?.map((u) => (
              <tr key={u.id}>
                <td>{u.username}{u.id === me.id && <span className="tag">{tr("вы")}</span>}{u.disabled && <span className="tag">{tr("отключён")}</span>}</td>
                <td>
                  <select value={u.role} onChange={(e) => act(() => api.updateUser(u.id, { role: e.target.value as Role }))}>
                    {ROLES.map((r) => <option key={r}>{r}</option>)}
                  </select>
                </td>
                <td className="dim">{u.source}</td>
                <td className="dim">{fmtAgo(u.last_login_ms)}</td>
                <td className="row">
                  <button className="btn" onClick={() => act(() => api.updateUser(u.id, { disabled: !u.disabled }))}>
                    {u.disabled ? tr("Включить") : tr("Отключить")}
                  </button>
                  <button className="btn danger" onClick={() => window.confirm(tr("Удалить {0}?", u.username)) && act(() => api.deleteUser(u.id))}>
                    {tr("Удалить")}
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {adding && <div className="panel">
        <h2>{tr("Новый пользователь")}</h2>
        <div className="row">
          <input placeholder={tr("логин (a-z0-9._-)")} value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} />
          <input type="password" autoComplete="new-password" placeholder={tr("пароль, от 12 символов")} value={form.password}
            onChange={(e) => setForm({ ...form, password: e.target.value })} />
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value as Role })}>
            {ROLES.map((r) => <option key={r}>{r}</option>)}
          </select>
          <button className="btn primary" disabled={!/^[a-z0-9._-]{1,64}$/.test(form.username) || form.password.length < 12}
            onClick={() => act(async () => { await api.createUser(form); setForm({ username: "", password: "", role: "viewer" }); setAdding(false); })}>
            {tr("Создать")}
          </button>
          <button className="btn" onClick={() => setAdding(false)}>{tr("Отмена")}</button>
        </div>
      </div>}
    </>
  );
}
