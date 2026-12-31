import { useState, type FormEvent } from "react";
import { api, ApiError, type User } from "./api";
import { lang, rememberLang, tr, type Lang } from "./i18n";

export function Login({ onLogin }: { onLogin: (u: User) => void }) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErr("");
    try {
      onLogin((await api.login(username, password)).user);
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : tr("CP недоступен"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel login" onSubmit={submit}>
      <h2>AIPossum Manager</h2>
      <div style={{ color: "var(--dim)", fontSize: 13, marginTop: -8, marginBottom: 12 }}>for NVIDIA DGX Spark</div>
      <input autoFocus autoComplete="username" placeholder={tr("Логин")} value={username} onChange={(e) => setUsername(e.target.value)} />
      <input type="password" autoComplete="current-password" placeholder={tr("Пароль")} value={password} onChange={(e) => setPassword(e.target.value)} />
      <button className="btn primary" disabled={busy || !username || !password}>{tr("Войти")}</button>
      {err && <div className="err">{err}</div>}
      <div className="row" style={{ justifyContent: "flex-end", marginTop: 12 }}>
        <select value={lang()} aria-label="Language"
          onChange={(e) => { if (rememberLang(e.target.value as Lang)) window.location.reload(); }}>
          <option value="ru">Русский</option>
          <option value="en">English</option>
        </select>
      </div>
    </form>
  );
}
