// Язык интерфейса — у пользователя в профиле (prefs.lang), до входа — localStorage или язык браузера.
// Исходные строки в коде — русские, tr() ищет перевод в locales/<язык>.json; полноту проверяет scripts/i18n.py.
// Словарь грузится до приложения (main.tsx): подписи в константах модулей вычисляются при загрузке, поэтому смена
// языка перезагружает страницу.
import { translator } from "./messages";

/** [код, название, локаль чисел и дат] */
export const LANGS = [
  ["en", "English", "en-GB"], ["ru", "Русский", "ru-RU"], ["de", "Deutsch", "de-DE"], ["fr", "Français", "fr-FR"],
  ["es", "Español", "es-ES"], ["it", "Italiano", "it-IT"], ["pt", "Português", "pt-BR"], ["zh", "简体中文", "zh-CN"],
  ["ja", "日本語", "ja-JP"], ["ko", "한국어", "ko-KR"],
] as const;
export type Lang = (typeof LANGS)[number][0];
type Dict = { ui: Record<string, string>; msg: Record<string, string> };
const FILES = import.meta.glob<{ default: Dict }>("./locales/*.json");
const KEY = "dgx.lang";
const known = (v?: string | null): Lang | undefined => LANGS.find(([l]) => l === v)?.[0];

function fromBrowser(): Lang {
  for (const l of navigator.languages ?? [navigator.language]) {
    const k = known(l?.slice(0, 2).toLowerCase());
    if (k) return k;
  }
  return "en";
}

function initial(): Lang {
  try {
    const v = known(localStorage.getItem(KEY));
    if (v) return v;
  } catch { /* приватный режим */ }
  return fromBrowser();
}

const cur: Lang = initial();
document.documentElement.lang = cur;
let ui: Dict["ui"] = {};
let msg = (s: string) => s;

/** Загрузить словарь; без него (связь пропала) страница откроется с исходными строками. */
export async function loadLang(): Promise<void> {
  if (cur === "ru") return;
  try {
    const d = (await FILES[`./locales/${cur}.json`]()).default;
    ui = d.ui;
    msg = translator(d.msg);
  } catch (e) { console.error("locale", cur, e); }
}

export const lang = () => cur;
/** Локаль для toLocale*String. */
export const locale = () => LANGS.find(([l]) => l === cur)![2];

/** Перевод: tr("Узлы: {0}", n). Плейсхолдеры {0}, {1}… — во всех языках. */
export function tr(ru: string, ...args: unknown[]): string {
  const s = ui[ru] ?? ru;
  return args.length ? s.replace(/\{(\d+)\}/g, (m, i) => (Number(i) < args.length ? String(args[Number(i)]) : m)) : s;
}

/** Перевод сообщения менеджера или агента (готовая русская строка с подставленными значениями). */
export const trMsg = (s: string) => msg(s);

/** Сохранить язык в браузере; true — язык сменился и страницу нужно перезагрузить. */
export function rememberLang(l: Lang | undefined): boolean {
  try { if (l) localStorage.setItem(KEY, l); else localStorage.removeItem(KEY); } catch { /* приватный режим */ }
  return (known(l) ?? fromBrowser()) !== cur;
}
