// Язык интерфейса (ru | en) — у пользователя в профиле (prefs.lang), до входа — localStorage или язык браузера.
// Исходные строки в коде — русские, tr() ищет перевод в EN; нет перевода — показывается русская строка.
// Смена языка перезагружает страницу: подписи в константах модулей (вкладки, колонки) вычисляются при загрузке.
import { EN } from "./en";

export type Lang = "ru" | "en";
const KEY = "dgx.lang";

function initial(): Lang {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "ru" || v === "en") return v;
  } catch { /* приватный режим */ }
  return typeof navigator !== "undefined" && /^ru\b/i.test(navigator.language || "") ? "ru" : "en";
}

let cur: Lang = initial();
if (typeof document !== "undefined") document.documentElement.lang = cur;

export const lang = () => cur;
/** Локаль для toLocale*String. */
export const locale = () => (cur === "ru" ? "ru-RU" : "en-GB");

/** Перевод: tr("Узлы: {0}", n). Плейсхолдеры {0}, {1}… — в обоих языках. */
export function tr(ru: string, ...args: unknown[]): string {
  const s = cur === "en" ? EN[ru] ?? ru : ru;
  return args.length ? s.replace(/\{(\d+)\}/g, (m, i) => (Number(i) < args.length ? String(args[Number(i)]) : m)) : s;
}

/** Сохранить язык в браузере; true — язык сменился и страницу нужно перезагрузить. */
export function rememberLang(l: Lang | undefined): boolean {
  const want = l ?? initialFromBrowser();
  try { if (l) localStorage.setItem(KEY, l); else localStorage.removeItem(KEY); } catch { /* приватный режим */ }
  return want !== cur;
}

function initialFromBrowser(): Lang {
  return /^ru\b/i.test(navigator.language || "") ? "ru" : "en";
}
