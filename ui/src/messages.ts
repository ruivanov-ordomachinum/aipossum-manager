// Сообщения менеджера и агента приходят по-русски, с подставленными значениями. Здесь они узнаются по шаблонам из
// locales/<язык>.json («msg») и собираются заново на языке страницы. Список шаблонов собирает scripts/i18n.py из кода.

const CYR = /[А-Яа-яЁё]/;
const HOLE = /\{(\d+)\}/;
const esc = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

/** Переводчик по словарю «шаблон → перевод». Незнакомый текст возвращается как есть. */
export function translator(dict: Record<string, string>): (s: string) => string {
  const whole: { re: RegExp; ids: number[]; to: string; weight: number }[] = [];
  const pieces: { re: RegExp; to: string; weight: number }[] = [];
  for (const [ru, to] of Object.entries(dict)) {
    const p = ru.split(HOLE);                    // текст, номер, текст, номер, текст…
    const text = p.filter((_, i) => i % 2 === 0);
    const weight = text.join("").length;
    if (p.length > 1) whole.push({ re: new RegExp(`^${text.map(esc).join("([\\s\\S]*?)")}$`), ids: p.filter((_, i) => i % 2).map(Number), to, weight });
    // кусок внутри составного сообщения: подстановки только по краям и в переводе там же
    const core = text.filter(Boolean);
    const q = to.split(HOLE);
    if (core.length !== 1 || q.length !== p.length || p.some((x, i) => i % 2 ? x !== q[i] : !x !== !q[i])) continue;
    pieces.push({ re: new RegExp(`(?<![А-Яа-яЁё])${esc(core[0])}(?![А-Яа-яЁё])`), to: q.filter((x, i) => i % 2 === 0 && x)[0], weight });
  }
  whole.sort((a, b) => b.weight - a.weight);
  pieces.sort((a, b) => b.weight - a.weight);
  const seen = new Map<string, string>();

  function run(s: string, depth: number): string {
    if (!CYR.test(s) || depth > 12) return s;
    if (Object.hasOwn(dict, s)) return dict[s];
    for (const w of whole) {
      const m = w.re.exec(s);
      if (!m) continue;
      const arg = new Map(w.ids.map((id, i) => [id, run(m[i + 1], depth + 1)]));
      return w.to.replace(/\{(\d+)\}/g, (x, i) => arg.get(Number(i)) ?? x);
    }
    for (const c of pieces) {
      const m = c.re.exec(s);
      if (m) return run(s.slice(0, m.index), depth + 1) + c.to + run(s.slice(m.index + m[0].length), depth + 1);
    }
    return s;
  }
  return (s) => {
    let t = seen.get(s);
    if (t === undefined) {
      if (seen.size > 2000) seen.clear();
      seen.set(s, t = run(s, 0));
    }
    return t;
  };
}

// Поля ответов API, где лежит текст менеджера, а не данные пользователя (имена, логи и переписку не трогаем).
const FIELDS = new Set(["error", "message", "reason", "note", "step"]);

/** Перевести такие поля в ответе; all — все строки (подробности ошибки). Исходный message остаётся в raw. */
export function localize(x: unknown, t: (s: string) => string, all = false): unknown {
  if (Array.isArray(x)) return x.map((v) => (all && typeof v === "string" ? t(v) : localize(v, t, all)));
  if (!x || typeof x !== "object") return x;
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(x)) {
    if (typeof v === "string" && (all || FIELDS.has(k))) {
      out[k] = t(v);
      if (k === "message" && out[k] !== v) out.raw = v;
    } else out[k] = localize(v, t, all);
  }
  return out;
}
