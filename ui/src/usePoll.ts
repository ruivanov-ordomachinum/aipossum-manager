import { useCallback, useEffect, useRef, useState } from "react";
import { ApiError } from "./api";

/** Периодический опрос; 401 → onAuthLost. Вкладка в фоне не опрашивает (при возврате — сразу обновление).
 *  Новый запрос — только при смене load (useCallback) или интервала: onAuthLost держим в ref, иначе инлайн-лямбда
 *  у вызывающего пересоздаёт refresh на каждый рендер и опрос идёт без паузы (2026-11-10: NodeCard крутил
 *  /nodes/{id}/history непрерывно, ~10% ядра CP на вкладку). */
export function usePoll<T>(load: () => Promise<T>, everyMs: number, onAuthLost: () => void) {
  const [data, setData] = useState<T | undefined>();
  const [err, setErr] = useState("");
  const authLost = useRef(onAuthLost);
  authLost.current = onAuthLost;
  const refresh = useCallback(() => {
    load().then((d) => { setData(d); setErr(""); }).catch((e) => {
      if (e instanceof ApiError && e.status === 401) authLost.current();
      else setErr(e instanceof Error ? e.message : String(e));
    });
  }, [load]);
  useEffect(() => {
    refresh();
    const t = setInterval(() => { if (!document.hidden) refresh(); }, everyMs);
    const onVis = () => { if (!document.hidden) refresh(); };
    document.addEventListener("visibilitychange", onVis);
    return () => { clearInterval(t); document.removeEventListener("visibilitychange", onVis); };
  }, [refresh, everyMs]);
  return { data, err, refresh };
}
