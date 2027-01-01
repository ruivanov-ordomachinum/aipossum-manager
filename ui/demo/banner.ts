// Полоса «это демо» поверх настоящего интерфейса.
const ru = (() => {
  try { const p = JSON.parse(localStorage.getItem("demo.prefs") || "{}"); if (p.lang) return p.lang === "ru"; } catch { /* нет */ }
  return navigator.language.startsWith("ru");
})();
const bar = document.createElement("div");
bar.setAttribute("role", "note");
bar.style.cssText = "position:fixed;left:50%;bottom:12px;transform:translateX(-50%);z-index:9999;padding:7px 14px;" +
  "border-radius:8px;background:#2b3a55;color:#fff;font:13px/1.35 system-ui,sans-serif;box-shadow:0 4px 16px #0006;" +
  "max-width:calc(100vw - 24px);text-align:center";
bar.innerHTML = ru
  ? "Демо: два DGX Spark с вымышленными данными, ничего не запускается. " +
    "<a style='color:#9cd0ff' href='https://github.com/ruivanov-ordomachinum/aipossum-manager'>Установить по-настоящему</a>"
  : "Demo: two DGX Spark nodes with made-up data. Nothing really runs. " +
    "<a style='color:#9cd0ff' href='https://github.com/ruivanov-ordomachinum/aipossum-manager'>Install the real thing</a>";
const close = document.createElement("button");
close.textContent = "×";
close.setAttribute("aria-label", ru ? "Скрыть" : "Hide");
close.style.cssText = "margin-left:10px;background:none;border:0;color:#fff;font-size:15px;cursor:pointer";
close.onclick = () => bar.remove();
bar.appendChild(close);
document.addEventListener("DOMContentLoaded", () => document.body.appendChild(bar));
if (document.readyState !== "loading") document.body.appendChild(bar);

// Ссылки на узел демо (ComfyUI на spark-1.local) никуда не ведут: вместо перехода — пояснение в полосе.
const text = bar.firstChild?.textContent ?? "";
document.addEventListener("click", (e) => {
  const a = (e.target as Element | null)?.closest?.("a[href]") as HTMLAnchorElement | null;
  if (!a || !a.hostname.endsWith(".local")) return;
  e.preventDefault();
  if (!bar.isConnected) document.body.appendChild(bar);
  if (bar.firstChild) bar.firstChild.textContent = ru
    ? "В настоящей установке здесь откроется ComfyUI на узле. "
    : "In a real install this opens ComfyUI on the node. ";
  setTimeout(() => { if (bar.firstChild) bar.firstChild.textContent = text; }, 5000);
}, true);
