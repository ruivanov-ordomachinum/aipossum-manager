// Тема интерфейса: светлая / тёмная / как в системе. Выбор — в профиле (prefs.theme), до входа — localStorage.
export type Theme = "light" | "dark" | "system";
const KEY = "dgx.theme";
const mq = typeof window !== "undefined" && window.matchMedia ? window.matchMedia("(prefers-color-scheme: light)") : null;

let pref: Theme = (() => {
  try {
    const v = localStorage.getItem(KEY);
    if (v === "light" || v === "dark" || v === "system") return v;
  } catch { /* приватный режим */ }
  return "system";
})();

const resolve = (t: Theme) => (t === "system" ? (mq?.matches ? "light" : "dark") : t);
const listeners = new Set<() => void>();

function paint() {
  document.documentElement.dataset.theme = resolve(pref);
  listeners.forEach((f) => f());
}

export const theme = () => pref;
export const resolvedTheme = () => resolve(pref);

export function applyTheme(t: Theme) {
  pref = t;
  try { localStorage.setItem(KEY, t); } catch { /* приватный режим */ }
  paint();
}

/** Подписка на смену темы (в т.ч. системной, когда выбрано «как в системе») — графики пересоздаются. */
export function onThemeChange(f: () => void) {
  listeners.add(f);
  return () => { listeners.delete(f); };
}

mq?.addEventListener?.("change", () => { if (pref === "system") paint(); });
if (typeof document !== "undefined") paint();
