import { Fragment, type ReactNode } from "react";

/** Небольшой безопасный Markdown для ответов модели: только React-элементы, без innerHTML (ответ модели и
 *  результаты поиска — недоверенный текст). Поддержка: ```код```, # заголовки, списки - * 1., > цитаты,
 *  **жирный**, *курсив*, `код`, [текст](http…), голые ссылки http(s) и таблицы GFM (| a | b | + |---|). Остальное — как текст. */

const INLINE = /(\*\*[^*]+\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^)\s]+\)|https?:\/\/[^\s<>)]+|\*[^*\s][^*]*\*)/g;

const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)+\|?\s*$/;
const cells = (l: string) => l.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
/** Начало таблицы: строка с | и следом строка-разделитель |---|---|. */
const tableAt = (lines: string[], i: number) => lines[i].includes("|") && i + 1 < lines.length && TABLE_SEP.test(lines[i + 1]);

function inline(text: string, key = ""): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  for (const m of text.matchAll(INLINE)) {
    const t = m[0], i = m.index ?? 0;
    if (i > last) out.push(text.slice(last, i));
    const k = `${key}-${i}`;
    if (t.startsWith("**")) out.push(<b key={k}>{inline(t.slice(2, -2), k)}</b>);
    else if (t.startsWith("`")) out.push(<code key={k}>{t.slice(1, -1)}</code>);
    else if (t.startsWith("[")) {
      const j = t.indexOf("](");
      out.push(<a key={k} href={t.slice(j + 2, -1)} target="_blank" rel="noopener noreferrer nofollow">{t.slice(1, j)}</a>);
    } else if (t.startsWith("http")) {
      const url = t.replace(/[.,;:!?]+$/, "");
      out.push(<a key={k} href={url} target="_blank" rel="noopener noreferrer nofollow">{url}</a>, t.slice(url.length));
    } else out.push(<i key={k}>{inline(t.slice(1, -1), k)}</i>);
    last = i + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Markdown({ text }: { text: string }) {
  const lines = text.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (l.trimStart().startsWith("```")) {
      const code: string[] = [];
      i++;
      while (i < lines.length && !lines[i].trimStart().startsWith("```")) code.push(lines[i++]);
      i++;
      blocks.push(<pre key={i} className="md-code">{code.join("\n")}</pre>);
      continue;
    }
    const h = /^(#{1,6})\s+(.*)$/.exec(l);
    if (h) { blocks.push(<div key={i} className={`md-h md-h${h[1].length}`}>{inline(h[2], `h${i}`)}</div>); i++; continue; }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(l)) {
      const ordered = /^\s*\d+[.)]\s+/.test(l);
      const items: ReactNode[] = [];
      while (i < lines.length && /^\s*([-*+]|\d+[.)])\s+/.test(lines[i])) {
        items.push(<li key={i}>{inline(lines[i].replace(/^\s*([-*+]|\d+[.)])\s+/, ""), `li${i}`)}</li>);
        i++;
      }
      blocks.push(ordered ? <ol key={i}>{items}</ol> : <ul key={i}>{items}</ul>);
      continue;
    }
    if (l.startsWith(">")) {
      const q: string[] = [];
      while (i < lines.length && lines[i].startsWith(">")) q.push(lines[i++].replace(/^>\s?/, ""));
      blocks.push(<blockquote key={i}>{q.map((x, k) => <Fragment key={k}>{inline(x, `q${i}${k}`)}<br /></Fragment>)}</blockquote>);
      continue;
    }
    if (tableAt(lines, i)) {
      const head = cells(l);
      const align = cells(lines[i + 1]).map((c) => (c.endsWith(":") ? (c.startsWith(":") ? "center" : "right") : undefined));
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) rows.push(cells(lines[i++]));
      blocks.push(<div key={i} className="md-table"><table>
        <thead><tr>{head.map((c, k) => <th key={k} style={{ textAlign: align[k] }}>{inline(c, `th${i}${k}`)}</th>)}</tr></thead>
        <tbody>{rows.map((r, j) => <tr key={j}>{head.map((_, k) => <td key={k} style={{ textAlign: align[k] }}>{inline(r[k] ?? "", `td${i}${j}${k}`)}</td>)}</tr>)}</tbody>
      </table></div>);
      continue;
    }
    if (/^\s*([-*_])\1{2,}\s*$/.test(l)) { blocks.push(<hr key={i} />); i++; continue; }
    if (!l.trim()) { i++; continue; }
    const p: string[] = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|>|\s*([-*+]|\d+[.)])\s+)/.test(lines[i])
      && !tableAt(lines, i)) p.push(lines[i++]);
    if (!p.length) { p.push(lines[i++]); }
    blocks.push(<p key={i}>{p.map((x, k) => <Fragment key={k}>{k > 0 && <br />}{inline(x, `p${i}${k}`)}</Fragment>)}</p>);
  }
  return <div className="md">{blocks}</div>;
}
