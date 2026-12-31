// Графики на uPlot (собран в бандл, без CDN — стенд может быть без интернета).
import { useEffect, useRef } from "react";
import uPlot from "uplot";
import "uplot/dist/uPlot.min.css";
import type { Bucket } from "./api";
import { locale, tr } from "./i18n";

const css = (v: string, fb: string) =>
  (typeof document !== "undefined" && getComputedStyle(document.documentElement).getPropertyValue(v).trim()) || fb;
/** Цвета графиков — из CSS-переменных темы (светлая/тёмная); читаются при отрисовке, смена темы пересоздаёт графики. */
export const C = {
  get green() { return css("--ok", "#3fb950"); },
  get blue() { return css("--link", "#58a6ff"); },
  get purple() { return css("--purple", "#d2a8ff"); },
  get warn() { return css("--warn", "#f0b429"); },
  get bad() { return css("--bad", "#ff5c5c"); },
  get dim() { return css("--dim", "#8b98a9"); },
  get line() { return css("--line", "#232e3d"); },
};
/** Категориальная палитра для рядов-сущностей (узлы, модели) на тёмной панели #121821 — порядок фиксирован,
 *  проверена валидатором dataviz (контраст ≥ 3:1, соседние пары различимы и при дальтонизме). Цвет — за сущностью:
 *  индекс берётся из устойчивого списка (узлы/модели по имени), а не из места ряда в ответе. */
const PALETTE_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c", "#9085e9", "#e66767"];
// светлая тема (панель #ffffff): те же оттенки, шаги для светлой поверхности; у трёх контраст < 3:1 — в легенде
// всегда подпись и значение
const PALETTE_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"];
export const palette = () =>
  typeof document !== "undefined" && document.documentElement.dataset.theme === "light" ? PALETTE_LIGHT : PALETTE_DARK;

export interface Series {
  key: string; label: string; color: string;
  scale?: number;                       // множитель значения (доля → %, байты → GiB)
  right?: boolean;                      // своя шкала справа (если порядок величин другой)
  fmt?: (v: number) => string;          // подпись в легенде
  dash?: number[];                      // пунктир (линия кластера, та же модель на другом узле)
}
export interface Threshold { value: number; color: string; label?: string }

/** Окна для графиков и шаг (≈ 300 точек, не меньше 10 с — шаг scrape Prometheus). */
export const WINDOWS = [
  { key: "1h", label: tr("1 ч"), ms: 3600e3 },
  { key: "6h", label: tr("6 ч"), ms: 6 * 3600e3 },
  { key: "24h", label: tr("24 ч"), ms: 24 * 3600e3 },
  { key: "7d", label: tr("7 д"), ms: 7 * 24 * 3600e3 },
] as const;
export type WindowKey = (typeof WINDOWS)[number]["key"];
export const stepFor = (ms: number) => Math.max(10, Math.round(ms / 1000 / 300));
export const windowMs = (k: WindowKey) => WINDOWS.find((w) => w.key === k)!.ms;

function thresholdsPlugin(th: Threshold[]): uPlot.Plugin {
  return {
    hooks: {
      draw: (u) => {
        const ctx = u.ctx;
        const { left, width, top, height } = u.bbox;
        for (const t of th) {
          const y = Math.round(u.valToPos(t.value, "y", true));
          if (y < top || y > top + height) continue;
          ctx.save();
          ctx.strokeStyle = t.color;
          ctx.setLineDash([5 * devicePixelRatio, 4 * devicePixelRatio]);
          ctx.lineWidth = devicePixelRatio;
          ctx.beginPath();
          ctx.moveTo(left, y);
          ctx.lineTo(left + width, y);
          ctx.stroke();
          if (t.label) {
            ctx.fillStyle = t.color;
            ctx.font = `${11 * devicePixelRatio}px system-ui, sans-serif`;
            ctx.textAlign = "right";
            ctx.textBaseline = "bottom";
            ctx.fillText(t.label, left + width - 4 * devicePixelRatio, y - 3 * devicePixelRatio);
          }
          ctx.restore();
        }
      },
    },
  };
}

function toData(data: Bucket[], series: Series[]): uPlot.AlignedData {
  return [
    data.map((b) => b.ts_ms / 1000),
    ...series.map((s) => data.map((b) => (b[s.key] === undefined ? null : (b[s.key] as number) * (s.scale ?? 1)))),
  ];
}

const tick = (spanS: number) => (_u: uPlot, splits: number[]) =>
  splits.map((s) => {
    const d = new Date(s * 1000);
    return spanS > 36 * 3600
      ? d.toLocaleDateString(locale(), { day: "2-digit", month: "2-digit" })
      : d.toLocaleTimeString(locale(), { hour: "2-digit", minute: "2-digit" });
  });

/** Линейный график по бакетам истории. yMin/yMax — фиксированная шкала (например 0–100 %). */
export function Chart({ data, series, height = 180, yMin, yMax, thresholds = [], spanMs }: {
  data: Bucket[]; series: Series[]; height?: number; yMin?: number; yMax?: number;
  thresholds?: Threshold[]; spanMs: number;
}) {
  const box = useRef<HTMLDivElement>(null);
  const plot = useRef<uPlot | null>(null);
  const shape = JSON.stringify([series.map((s) => [s.key, s.label, s.color, s.scale, s.right, s.dash]), height, yMin, yMax, thresholds, spanMs]);

  useEffect(() => {
    const el = box.current!;
    // без курсора легенда показывает последнее значение ряда, а не «—»
    const fmtOf = (s: Series) => (u: uPlot, v: number | null, si: number, idx: number | null) => {
      if (idx == null) {
        const col = u.data[si] as (number | null)[];
        for (let i = col.length - 1; i >= 0; i--) if (col[i] != null) { v = col[i]; break; }
      }
      return v == null ? "—" : s.fmt ? s.fmt(v) : v.toFixed(1);
    };
    const hasRight = series.some((s) => s.right);
    const opts: uPlot.Options = {
      width: el.clientWidth || 600,
      height,
      plugins: [thresholdsPlugin(thresholds)],
      cursor: { points: { size: 6 } },
      legend: { live: true },
      scales: {
        y2: { range: (_u, _lo, hi) => [0, hi && hi > 0 ? hi * 1.1 : 1] },
        x: { time: true, range: () => [(Date.now() - spanMs) / 1000, Date.now() / 1000] },
        y: {
          range: (_u, lo, hi) => {
            const top = Math.max(hi ?? 0, ...thresholds.map((t) => t.value * 1.05));
            return [yMin ?? Math.min(0, lo ?? 0), yMax ?? (top > 0 ? top * 1.1 : 1)];
          },
        },
      },
      axes: [
        { stroke: C.dim, grid: { stroke: C.line, width: 1 }, ticks: { stroke: C.line }, values: tick(spanMs / 1000) },
        { stroke: C.dim, grid: { stroke: C.line, width: 1 }, ticks: { stroke: C.line }, size: 52 },
        ...(hasRight ? [{ scale: "y2", side: 1 as const, stroke: C.dim, grid: { show: false }, ticks: { stroke: C.line }, size: 56 }] : []),
      ],
      series: [
        { label: tr("Время"), value: (_u, v) => (v == null ? "—" : new Date(v * 1000).toLocaleString(locale())) },
        ...series.map((s) => ({ scale: s.right ? "y2" : "y", label: s.right ? tr("{0} (справа)", s.label) : s.label, stroke: s.color, width: s.dash ? 1.4 : 2, dash: s.dash, spanGaps: false, points: { show: false }, value: fmtOf(s) })),
      ],
    };
    const u = new uPlot(opts, toData(data, series), el);
    plot.current = u;
    const ro = new ResizeObserver(() => u.setSize({ width: el.clientWidth, height }));
    ro.observe(el);
    return () => { ro.disconnect(); u.destroy(); plot.current = null; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [shape]);

  useEffect(() => {
    plot.current?.setData(toData(data, series));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data]);

  return <div ref={box} className="chart" />;
}

/** Мини-график без осей для карточек (SVG — дешевле uPlot на каждую карточку). */
export function Sparkline({ values, max, color = C.green, height = 34 }: { values: number[]; max?: number; color?: string; height?: number }) {
  if (values.length < 2) return <div className="spark-empty dim">{tr("нет истории")}</div>;
  const top = max ?? Math.max(...values, 1);
  const w = 100;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${height - (Math.min(v, top) / top) * (height - 2) - 1}`);
  return (
    <svg className="spark" viewBox={`0 0 ${w} ${height}`} preserveAspectRatio="none" height={height}>
      <polygon points={`0,${height} ${pts.join(" ")} ${w},${height}`} fill={color} opacity={0.15} />
      <polyline points={pts.join(" ")} fill="none" stroke={color} strokeWidth={1.5} vectorEffect="non-scaling-stroke" />
    </svg>
  );
}
