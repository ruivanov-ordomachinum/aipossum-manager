import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./theme";                         // тема — до первой отрисовки, без мигания
import { loadLang } from "./i18n";
import "./styles.css";

// приложение — после словаря: подписи в константах модулей переводятся при загрузке модуля
void loadLang().then(() => import("./App")).then(({ App }) =>
  createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>));
