import { useEffect, useState } from "react";
import { api, atLeast, type About, type User } from "./api";
import { Alerts } from "./Alerts";
import { BenchPage } from "./Bench";
import { RequestsPage } from "./Requests";
import { ErrorBoundary } from "./ErrorBoundary";
import { ChatPage } from "./Chat";
import { ClusterPage } from "./Cluster";
import { Login } from "./Login";
import { Engines } from "./Engines";
import { Library } from "./Library";
import { Models } from "./Models";
import { Nodes } from "./Nodes";
import { UpdateNotice } from "./Updates";
import { Users } from "./Users";
import { LANGS, lang, rememberLang, tr, type Lang } from "./i18n";
import { applyTheme, onThemeChange, theme, type Theme } from "./theme";

type Page = "cluster" | "models" | "chat" | "requests" | "bench" | "weights" | "engines" | "nodes" | "alerts" | "users";

export function App() {
  const [user, setUser] = useState<User | null | undefined>(undefined);
  const [page, setPage] = useState<Page>(() => {
    const p = sessionStorage.getItem("dgx.page");           // после обновления менеджера — обратно к его итогу
    sessionStorage.removeItem("dgx.page");
    return p === "nodes" ? p : "cluster";
  });
  const [chatModel, setChatModel] = useState<string>();
  const [about, setAbout] = useState<About | null>(null);

  const [themeKey, setThemeKey] = useState(0);         // смена темы пересоздаёт страницу — графики берут новые цвета
  useEffect(() => onThemeChange(() => setThemeKey((k) => k + 1)), []);

  /** Профиль пришёл (вход или /me): тема и язык — из настроек пользователя; другой язык — перезагрузка. */
  const adopt = (u: User | null) => {
    if (u?.prefs?.theme && u.prefs.theme !== theme()) applyTheme(u.prefs.theme);
    if (u?.prefs?.lang && rememberLang(u.prefs.lang)) { window.location.reload(); return; }
    setUser(u);
  };

  useEffect(() => {
    api.me().then(adopt).catch(() => setUser(null));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {                                    // только после входа: анониму версия не показывается
    if (user) api.about().then(setAbout).catch(() => {});
  }, [user]);

  if (user === undefined) return null;
  if (user === null) return <Login onLogin={adopt} />;

  const setTheme = (t: Theme) => { applyTheme(t); api.setPrefs({ theme: t }).then(setUser).catch(() => {}); };
  const setLang = (l: Lang) => {
    api.setPrefs({ lang: l }).catch(() => {}).finally(() => { rememberLang(l); window.location.reload(); });
  };

  const onAuthLost = () => setUser(null);
  return (
    <>
      <header>
        <div className="logo" title="AIPossum Manager for NVIDIA DGX Spark">AIPossum <span>Manager</span></div>
        <nav>
          <button className={page === "cluster" ? "on" : ""} onClick={() => setPage("cluster")}>{tr("Обзор")}</button>
          <button className={page === "models" ? "on" : ""} onClick={() => setPage("models")}>{tr("Модели")}</button>
          {atLeast(user, "operator") && <button className={page === "chat" ? "on" : ""} onClick={() => setPage("chat")}>{tr("Чат")}</button>}
          <button className={page === "requests" ? "on" : ""} onClick={() => setPage("requests")}>{tr("Запросы")}</button>
          <button className={page === "bench" ? "on" : ""} onClick={() => setPage("bench")}>{tr("Бенчмарк")}</button>
          <button className={page === "weights" ? "on" : ""} onClick={() => setPage("weights")}>{tr("Веса")}</button>
          <button className={page === "engines" ? "on" : ""} onClick={() => setPage("engines")}>{tr("Движки")}</button>
          <button className={page === "nodes" ? "on" : ""} onClick={() => setPage("nodes")}>{tr("Узлы")}</button>
          <button className={page === "alerts" ? "on" : ""} onClick={() => setPage("alerts")}>{tr("Алерты")}</button>
          {atLeast(user, "admin") && (
            <button className={page === "users" ? "on" : ""} onClick={() => setPage("users")}>{tr("Пользователи")}</button>
          )}
        </nav>
        <div className="who">
          <span className="prefs">
            <select value={theme()} onChange={(e) => setTheme(e.target.value as Theme)} title={tr("Тема")} aria-label={tr("Тема")}>
              <option value="system">{tr("◐ как в системе")}</option>
              <option value="light">{tr("☀ светлая")}</option>
              <option value="dark">{tr("☾ тёмная")}</option>
            </select>
            <select value={lang()} onChange={(e) => setLang(e.target.value as Lang)} title={tr("Язык")} aria-label={tr("Язык")}>
              {LANGS.map(([l, name]) => <option key={l} value={l}>{name}</option>)}
            </select>
          </span>
          <span>{user.display_name || user.username}<span className="role"> · {user.role}</span></span>
          <button className="btn" onClick={() => api.logout().finally(onAuthLost)}>{tr("Выйти")}</button>
        </div>
      </header>
      {atLeast(user, "admin") && <UpdateNotice onOpen={() => setPage("nodes")} />}
      <main key={themeKey}>
        <ErrorBoundary resetKey={page}>
        {page === "cluster" && <ClusterPage user={user} onAuthLost={onAuthLost} />}
        {page === "models" && <Models user={user} onAuthLost={onAuthLost} onChat={(id) => { setChatModel(id); setPage("chat"); }} />}
        {page === "chat" && <ChatPage user={user} onAuthLost={onAuthLost} modelId={chatModel} onModel={setChatModel} />}
        {page === "requests" && <RequestsPage user={user} onAuthLost={onAuthLost} />}
        {page === "bench" && <BenchPage user={user} onAuthLost={onAuthLost} />}
        {page === "weights" && <Library user={user} onAuthLost={onAuthLost} />}
        {page === "engines" && <Engines user={user} onAuthLost={onAuthLost} />}
        {page === "nodes" && <Nodes user={user} onAuthLost={onAuthLost} />}
        {page === "alerts" && <Alerts user={user} onAuthLost={onAuthLost} />}
        {page === "users" && atLeast(user, "admin") && <Users me={user} onAuthLost={onAuthLost} />}
        </ErrorBoundary>
      </main>
      {about && (
        <footer title={[about.built_at && tr("собрано {0}", about.built_at), about.gateway_image && tr("шлюз {0}", about.gateway_image)].filter(Boolean).join("\n")}>
          {about.product} v{about.version}
          {about.commit && <> · <code>{about.commit}</code></>}
          {about.built_at && <> · {about.built_at.slice(0, 10)}</>}
        </footer>
      )}
    </>
  );
}
