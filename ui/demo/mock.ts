// Демо без сервера: подменяет fetch/XHR к /api/v1 ответами вымышленного кластера из двух DGX Spark.
// Состояние живёт в памяти вкладки; ничего не запускается. Формы ответов — как в src/api.ts.
/* eslint-disable @typescript-eslint/no-explicit-any */

// Хранилище может быть запрещено (встроенная страница, приватный режим) — тогда в памяти вкладки.
try { localStorage.getItem("demo.probe"); } catch {
  const mem = new Map<string, string>();
  const shim = { getItem: (k: string) => mem.get(k) ?? null, setItem: (k: string, v: string) => void mem.set(k, String(v)),
    removeItem: (k: string) => void mem.delete(k), clear: () => mem.clear(), key: (i: number) => [...mem.keys()][i] ?? null,
    get length() { return mem.size; } };
  try { Object.defineProperty(window, "localStorage", { value: shim, configurable: true }); } catch { /* не вышло */ }
}

const GiB = 2 ** 30;
const now = () => Date.now();
const MIN = 60_000, HOUR = 3_600_000, DAY = 86_400_000;
const T0 = now();
let seq = 1;
const rid = (p: string) => `${p}-${(seq++).toString(36)}${Math.random().toString(36).slice(2, 6)}`;

// ── детерминированный «шум» ─────────────────────────────────────────────────────────────────────────
const wave = (t: number, period: number, phase = 0) => Math.sin((t / period) * 2 * Math.PI + phase);
const noise = (t: number, k = 1) => (Math.sin(t / 97_001 * k) + Math.sin(t / 41_903 * k + 1.3) + 0.5 * Math.sin(t / 13_911 * k + 2.1)) / 2.5;

// ── пользователь ────────────────────────────────────────────────────────────────────────────────────
const prefs = () => { try { return JSON.parse(localStorage.getItem("demo.prefs") || "{}"); } catch { return {}; } };
const me = () => ({ id: "u-admin", username: "demo", display_name: "Demo admin", role: "admin", source: "local",
  last_login_ms: T0, prefs: prefs() });
const users: any[] = [
  me(),
  { id: "u-ops", username: "operator", display_name: "Ops team", role: "operator", source: "local", last_login_ms: T0 - 3 * HOUR },
  { id: "u-view", username: "viewer", role: "viewer", source: "local", last_login_ms: T0 - 2 * DAY },
];

// ── узлы ────────────────────────────────────────────────────────────────────────────────────────────
const MEM = 119.7 * GiB;
const nodes: any[] = [
  { id: "n-spark-1", name: "spark-1", status: "online", address: "10.10.10.1", is_cp: true, gpu_capability: "12.1",
    driver_version: "580.178.04", mem_total_bytes: MEM, agent_version: "0.4.2+demo", paired_at_ms: T0 - 50 * DAY, tags: [] },
  { id: "n-spark-2", name: "spark-2", status: "online", address: "10.10.10.2", is_cp: false, gpu_capability: "12.1",
    driver_version: "580.178.04", mem_total_bytes: MEM, agent_version: "0.4.2+demo", paired_at_ms: T0 - 48 * DAY, tags: [] },
];

// ── модели ──────────────────────────────────────────────────────────────────────────────────────────
const hf = (repo: string, mode = "snapshot", file?: string) => ({ source_kind: "hf", hf: { repo, mode, file, revision: "main" } });
const models: any[] = [
  { id: "m-qwen", name: "qwen3-30b-a3b", display_name: "Qwen3 30B-A3B FP8", status: "serving", task: "chat", engine: "vllm:0.30.0",
    context_length: 65536, n_parallel: 8, budget_bytes: 40 * GiB, node_ids: ["n-spark-1"], placement_node_id: "n-spark-1",
    serving_port: 18000, protected: true, aliases: ["qwen3"], relocation_policy: "migrate", replicas: ["m-qwen-r"],
    extra_args: ["--reasoning-parser", "qwen3", "--enable-auto-tool-choice", "--tool-call-parser", "hermes"],
    speculative: { method: "eagle3", num_speculative_tokens: 3, draft: { source_kind: "hf", hf: { repo: "example/Qwen3-30B-A3B-EAGLE3" } } },
    sampling: { temperature: 0.7, top_p: 0.8, top_k: 20 },
    weights: { ...hf("Qwen/Qwen3-30B-A3B-FP8"), size_bytes: 31.2 * GiB }, quant: "fp8", kv_cache_dtype: "fp8", updated_at_ms: T0 - 6 * HOUR },
  { id: "m-qwen-r", name: "qwen3-30b-a3b@spark-2", display_name: "Qwen3 30B-A3B FP8 (replica)", status: "serving", task: "chat",
    engine: "vllm:0.30.0", context_length: 65536, n_parallel: 8, budget_bytes: 40 * GiB, node_ids: ["n-spark-2"],
    placement_node_id: "n-spark-2", serving_port: 18001, protected: true, replica_of: "m-qwen", relocation_policy: "stop",
    weights: { ...hf("Qwen/Qwen3-30B-A3B-FP8"), size_bytes: 31.2 * GiB }, quant: "fp8", updated_at_ms: T0 - 6 * HOUR },
  { id: "m-oss", name: "gpt-oss-120b", display_name: "gpt-oss 120B MXFP4", status: "serving", task: "chat", engine: "vllm:0.30.0",
    context_length: 131072, n_parallel: 4, budget_bytes: 62 * GiB, node_ids: ["n-spark-2"], placement_node_id: "n-spark-2",
    serving_port: 18002, protected: false, aliases: ["gpt-oss"], relocation_policy: "migrate",
    extra_args: ["--reasoning-parser", "openai_gptoss"], sampling: { temperature: 1.0, reasoning: "medium" },
    weights: { ...hf("openai/gpt-oss-120b"), size_bytes: 60.8 * GiB }, quant: "mxfp4", updated_at_ms: T0 - 2 * DAY },
  { id: "m-gemma", name: "gemma-3-27b-q4", display_name: "Gemma 3 27B Q4_K_M", status: "stopped", task: "chat",
    engine: "llama.cpp:b6400-gb10", context_length: 32768, n_parallel: 2, budget_bytes: 22 * GiB, node_ids: [], n_gpu_layers: 999,
    relocation_policy: "migrate", weights: { ...hf("example/gemma-3-27b-it-GGUF", "file", "gemma-3-27b-it-Q4_K_M.gguf"), size_bytes: 15.4 * GiB },
    quant: "Q4_K_M", updated_at_ms: T0 - 4 * DAY },
  { id: "m-embed", name: "bge-m3", display_name: "BGE-M3 embeddings", status: "serving", task: "embeddings", engine: "vllm:0.30.0",
    context_length: 8192, n_parallel: 16, budget_bytes: 6 * GiB, node_ids: ["n-spark-1"], placement_node_id: "n-spark-1",
    serving_port: 18003, protected: false, aliases: [], relocation_policy: "migrate",
    weights: { ...hf("BAAI/bge-m3"), size_bytes: 2.2 * GiB }, updated_at_ms: T0 - 9 * DAY },
  { id: "m-comfy", name: "comfy", display_name: "ComfyUI · FLUX", status: "stopped", task: "image", engine: "comfyui:0.3.60",
    budget_bytes: 24 * GiB, node_ids: [], relocation_policy: "stop",
    weights: { source_kind: "local", local_path: "/home/user/comfyui/models", size_bytes: 33 * GiB }, updated_at_ms: T0 - 3 * DAY },
];
const published: Record<string, { name: string; model_id: string; aliases?: string[] }> = {};
for (const m of models) if (["m-qwen", "m-oss", "m-embed"].includes(m.id)) published[m.name] = { name: m.name, model_id: m.id, aliases: m.aliases };
for (const m of models) if (m.weights.source_kind === "hf") {
  m.weights.cache_path = `/home/user/models/hub/${m.weights.hf.repo.replace("/", "--")}@main`;
  if (m.status === "serving" || m.id === "m-gemma") m.weights.downloaded_at_ms = T0 - 10 * DAY;
}
const transitions: Record<string, any[]> = {};
const setStatus = (m: any, to: string, reason: string) => {
  (transitions[m.id] ??= []).unshift({ ts_ms: now(), from_status: m.status, to_status: to, reason });
  m.status = to; m.updated_at_ms = now();
};
for (const m of models) transitions[m.id] = [
  { ts_ms: m.updated_at_ms, from_status: "loading", to_status: m.status, reason: m.status === "serving" ? "health ok" : "stop by operator" },
  { ts_ms: m.updated_at_ms - 4 * MIN, from_status: "queued", to_status: "loading", reason: "placed" },
];

// ── операции ────────────────────────────────────────────────────────────────────────────────────────
const operations: any[] = [];
function op(kind: string, payload: Record<string, unknown>, ms: number, onDone?: () => void, steps: string[] = []) {
  const o: any = { id: rid("op"), kind, status: "running", payload, created_at_ms: now(), result: { progress_pct: 0, message: steps[0] ?? "" } };
  operations.unshift(o);
  const t0 = now();
  const tick = setInterval(() => {
    const pct = Math.min(100, Math.round(((now() - t0) / ms) * 100));
    o.result = { progress_pct: pct, message: steps[Math.min(steps.length - 1, Math.floor((pct / 100) * steps.length))] ?? "" };
    if (pct >= 100) { clearInterval(tick); o.status = "succeeded"; o.finished_at_ms = now(); onDone?.(); }
  }, 400);
  return o;
}

function startModel(m: any, nodeId?: string) {
  const node = nodeId ?? m.placement_node_id ?? (usedOn("n-spark-1") + m.budget_bytes < MEM ? "n-spark-1" : "n-spark-2");
  m.placement_node_id = node; m.node_ids = [node];
  m.serving_port ??= 18010 + seq;
  setStatus(m, "queued", "start by operator");
  setTimeout(() => setStatus(m, "loading", "placed on " + nodeName(node)), 800);
  const steps = ["pulling weights from cache", "starting container", "loading weights", "compiling CUDA graphs", "health check"];
  return op("model.start", { model_id: m.id, node_id: node }, 9000, () => {
    m.progress = undefined; setStatus(m, "serving", "health ok");
  }, steps);
}
function stopModel(m: any, action: "stop" | "restart", then: (m: any) => void) {
  m.stopping = { action, since_ms: now() };
  return op("model.stop", { model_id: m.id }, 5000, () => { m.stopping = undefined; then(m); });
}
const nodeName = (id: string) => nodes.find((n) => n.id === id)?.name ?? id;
const usedOn = (id: string) => models.filter((m) => m.node_ids?.includes(id) && ["serving", "loading", "queued", "idle"].includes(m.status))
  .reduce((s, m) => s + (m.budget_bytes ?? 0), 0);

// ── телеметрия ──────────────────────────────────────────────────────────────────────────────────────
function tps(m: any, t: number) {
  if (m.status !== "serving" || m.task !== "chat") return 0;
  const base = m.id === "m-oss" ? 38 : m.id === "m-qwen" ? 95 : 70;
  const busy = Math.max(0.15, 0.55 + 0.45 * wave(t, 40 * MIN, m.id.length) + 0.3 * noise(t, m.id.length));
  return +(base * busy * (1 + Math.max(0, wave(t, 9 * MIN, m.id.length)))).toFixed(1);
}
function nodeTel(n: any, t: number) {
  const on = models.filter((m) => m.node_ids?.includes(n.id) && m.status === "serving");
  const load = on.reduce((s, m) => s + tps(m, t), 0);
  const gpu = Math.min(99, 6 + load * 0.55 + 4 * noise(t, n.name.length));
  const used = usedOn(n.id) + 7.5 * GiB + 0.6 * GiB * noise(t, 2);
  const temp = 46 + gpu * 0.32 + 2 * noise(t, 3);
  return {
    ts_ms: t, gpu_utilization_percent: +gpu.toFixed(1), gpu_temperature: +temp.toFixed(1), soc_temperature: +(temp + 8.5).toFixed(1),
    memory_used: used, memory_total: MEM, swap_used: 0, disk_used: (n.is_cp ? 1.21 : 0.86) * 1024 * GiB, disk_total: 3.67 * 1024 * GiB,
    nvme_temperature: +(41 + 3 * noise(t, 5)).toFixed(1), power_usage: +(38 + gpu * 0.9).toFixed(0), power_limit: 240,
    cpu_utilization_percent: +(4 + load * 0.05 + 3 * Math.abs(noise(t, 7))).toFixed(1), load1: +(0.6 + load / 60).toFixed(2),
    env_overhead_pct: 0.4, mem_used_unmanaged: 7.5 * GiB,
  };
}
function modelMetrics(m: any, t: number) {
  const g = tps(m, t);
  const serving = m.status === "serving";
  return {
    model_id: m.id, ts_ms: t, status: m.status, uptime_ms: serving ? t - (m.updated_at_ms ?? T0) : undefined,
    tokens_per_sec: serving ? g : undefined, prompt_tokens_per_sec: serving ? +(g * 11 + 40).toFixed(0) : undefined,
    ttft_p50_ms: serving ? +(140 + 60 * Math.abs(noise(t, 4))).toFixed(0) : undefined,
    ttft_p95_ms: serving ? +(420 + 260 * Math.abs(noise(t, 6))).toFixed(0) : undefined,
    tpot_p95_ms: serving ? +(14 + 5 * Math.abs(noise(t, 8))).toFixed(1) : undefined,
    itl_ms: serving ? +(10.5 + 3 * Math.abs(noise(t, 9))).toFixed(1) : undefined,
    queue_depth: serving ? Math.max(0, Math.round(noise(t, 3) * 2)) : 0, active_requests: serving ? Math.max(1, Math.round(g / 30)) : 0,
    cache_hit_rate: serving ? +(0.62 + 0.15 * noise(t, 2)).toFixed(3) : undefined,
    kv_cache_usage: serving ? +(0.28 + 0.2 * Math.abs(noise(t, 5))).toFixed(3) : undefined,
    spec_acceptance: serving && m.speculative ? +(0.71 + 0.05 * noise(t, 4)).toFixed(3) : undefined,
    requests_total: serving ? Math.round((t - T0 + 30 * DAY) / 9000) : 0, errors_total: 3,
  };
}
const buckets = (from: number, step: number, f: (t: number) => Record<string, number | undefined>) => {
  const out: any[] = [];
  const s = Math.max(step * 1000, 5000);
  for (let t = Math.floor(from / s) * s; t <= now(); t += s) out.push({ ts_ms: t, ...f(t) });
  return out;
};

function clusterNow() {
  const t = now();
  const tel = nodes.filter((n) => n.status !== "offline").map((n) => nodeTel(n, t));
  const chat = models.filter((m) => m.status === "serving");
  return {
    cluster_id: "demo", nodes_total: nodes.length, nodes_online: tel.length, models_serving: chat.length,
    models_active: models.filter((m) => ["serving", "loading", "queued"].includes(m.status)).length,
    alerts_active: alerts.filter((a) => a.state === "active").length,
    mem_used: tel.reduce((s, x) => s + x.memory_used, 0), mem_total: tel.length * MEM,
    gpu_util_avg: tel.reduce((s, x) => s + x.gpu_utilization_percent, 0) / (tel.length || 1),
    cpu_util_avg: tel.reduce((s, x) => s + x.cpu_utilization_percent, 0) / (tel.length || 1),
    power_w: tel.reduce((s, x) => s + Number(x.power_usage), 0), temp_max_c: Math.max(...tel.map((x) => x.soc_temperature)),
    disk_used: tel.reduce((s, x) => s + x.disk_used, 0), disk_total: tel.reduce((s, x) => s + x.disk_total, 0),
    ttft_p95_ms: 480, cache_hit_avg: 0.64, tokens_per_sec: chat.reduce((s, m) => s + tps(m, t), 0), ts_ms: t,
  };
}
function split(metric: string, from: number, step: number) {
  if (metric === "tps") {
    const ms = models.filter((m) => m.task === "chat" && m.node_ids?.length);
    const series = ms.map((m) => ({ key: `${m.id}@${m.node_ids[0]}`, node_id: m.node_ids[0], node: nodeName(m.node_ids[0]), model_id: m.id, model: m.name }));
    return { metric, series, buckets: buckets(from, step, (t) => {
      const r: any = {}; let tot = 0;
      for (const m of ms) { const v = tps(m, t); r[`${m.id}@${m.node_ids[0]}`] = v; tot += v; }
      r._total = tot; return r;
    }) };
  }
  const field: Record<string, string> = { gpu: "gpu_utilization_percent", cpu: "cpu_utilization_percent", mem: "memory_used", power: "power_usage" };
  if (metric === "temp") {
    const series = nodes.flatMap((n) => [{ key: `${n.id}:gpu`, node_id: n.id, node: n.name, sensor: "gpu" }, { key: `${n.id}:soc`, node_id: n.id, node: n.name, sensor: "soc" }]);
    return { metric, series, buckets: buckets(from, step, (t) => Object.fromEntries(nodes.flatMap((n) => {
      const x = nodeTel(n, t); return [[`${n.id}:gpu`, x.gpu_temperature], [`${n.id}:soc`, x.soc_temperature]];
    }))) };
  }
  const f = field[metric] ?? "gpu_utilization_percent";
  const series = nodes.map((n) => ({ key: n.id, node_id: n.id, node: n.name }));
  return { metric, series, buckets: buckets(from, step, (t) => {
    const vals = nodes.map((n) => Number((nodeTel(n, t) as any)[f]));
    const r: any = Object.fromEntries(nodes.map((n, i) => [n.id, vals[i]]));
    r._total = metric === "power" ? vals.reduce((a, b) => a + b, 0) : vals.reduce((a, b) => a + b, 0) / vals.length;
    return r;
  }) };
}

// ── движки, веса ────────────────────────────────────────────────────────────────────────────────────
const engines: any[] = [
  { engine: "vllm", version: "0.30.0", env_id: "vllm:0.30.0", image: "vllm/vllm-openai:v0.30.0", status: "ready", source: "pull", nodes: ["n-spark-1", "n-spark-2"] },
  { engine: "vllm", version: "nightly-gb10", env_id: "vllm:nightly-gb10", image: "dgx-kit/vllm:nightly-gb10", status: "ready", source: "build", nodes: ["n-spark-1"] },
  { engine: "llama.cpp", version: "b6400-gb10", env_id: "llama.cpp:b6400-gb10", image: "dgx-kit/llamacpp:b6400-gb10", status: "ready", source: "build", nodes: ["n-spark-1", "n-spark-2"] },
  { engine: "comfyui", version: "0.3.60", env_id: "comfyui:0.3.60", image: "dgx-kit/comfyui:0.3.60-gb10", status: "ready", source: "build", nodes: ["n-spark-1"] },
];
const weightsEntries = () => {
  const e: any[] = [];
  for (const m of models) {
    if (m.weights.source_kind === "local") continue;
    const nids = m.replica_of ? [] : ["n-spark-1", "n-spark-2"];
    for (const nid of nids) e.push({
      node_id: nid, node_name: nodeName(nid), path: `/home/user/models/hub/${m.weights.hf.repo.replace("/", "--")}@main`,
      kind: m.weights.hf.mode === "file" ? "gguf" : "hf", format: m.weights.hf.mode === "file" ? "gguf" : "safetensors",
      size_bytes: m.weights.size_bytes, complete: true, mtime_ms: T0 - 10 * DAY, repo: m.weights.hf.repo, revision: "main",
      used_by: models.filter((x) => x.weights.hf?.repo === m.weights.hf.repo).map((x) => ({ id: x.id, name: x.name, role: "weights" })),
    });
  }
  e.push({ node_id: "n-spark-1", node_name: "spark-1", path: "/home/user/models/hub/Qwen--Qwen2.5-7B-Instruct@main", kind: "hf",
    format: "safetensors", size_bytes: 14.2 * GiB, complete: true, mtime_ms: T0 - 40 * DAY, repo: "Qwen/Qwen2.5-7B-Instruct", used_by: [] });
  return e;
};

// ── шлюз, запросы ───────────────────────────────────────────────────────────────────────────────────
const keys: any[] = [
  { id: "k-app", name: "support-bot", hint: "sk-…a91f", scopes: ["qwen3", "bge-m3"], created_at_ms: T0 - 30 * DAY, last_used_at_ms: T0 - 20_000, created_by: "demo" },
  { id: "k-ide", name: "ide-assistant", hint: "sk-…77c2", scopes: ["qwen3", "gpt-oss"], created_at_ms: T0 - 12 * DAY, last_used_at_ms: T0 - 4 * MIN, created_by: "demo" },
  { id: "k-batch", name: "nightly-batch", hint: "sk-…0d3e", scopes: [], created_at_ms: T0 - 5 * DAY, last_used_at_ms: T0 - 9 * HOUR, created_by: "operator" },
];
const routes: any[] = [
  { id: "r-smart", alias: "smart", targets: [{ name: "gpt-oss", weight: 1, order: 1 }, { name: "qwen3", weight: 1, order: 2 }], updated_at_ms: T0 - 3 * DAY },
];
const reqs: any[] = [];
for (let i = 0; i < 180; i++) {
  const t = T0 - i * 47_000 - (i % 7) * 3000;
  const m = [models[0], models[2], models[0], models[4], models[0], models[2]][(i * 5 + (i >> 2)) % 6];
  const k = keys[(i * 7 + (i >> 3)) % 3];
  const out = m.task === "embeddings" ? 0 : 60 + ((i * 7919) % 1400);
  reqs.push({ request_id: `req-${i}`, ts_ms: t, model_id: m.id, model_name: m.aliases?.[0] ?? m.name, key: k.name,
    tokens_in: 150 + ((i * 104729) % 9000), tokens_out: out, ttft_ms: 110 + ((i * 6151) % 650), latency_ms: 250 + out * (m.id === "m-oss" ? 24 : 11),
    status: i % 61 === 7 ? "abort" : "ok", client_ip: "192.168.1." + (20 + ((i * 3) % 4)), error: i % 61 === 7 ? "client disconnected" : undefined });
}

// ── алерты ──────────────────────────────────────────────────────────────────────────────────────────
const rules: any[] = [
  { id: "ar-gpu-temp-w", severity: "warning", metric: "gpu_temperature", threshold: 80, scope: "node", enabled: true },
  { id: "ar-gpu-temp-c", severity: "critical", metric: "gpu_temperature", threshold: 87, scope: "node", enabled: true },
  { id: "ar-soc-temp-w", severity: "warning", metric: "soc_temperature", threshold: 90, scope: "node", enabled: true },
  { id: "ar-soc-temp-c", severity: "critical", metric: "soc_temperature", threshold: 97, scope: "node", enabled: true },
  { id: "ar-mem", severity: "warning", metric: "memory_used_pct", threshold: 95, scope: "node", enabled: true },
  { id: "ar-disk", severity: "warning", metric: "disk_used_pct", threshold: 90, scope: "node", enabled: true },
  { id: "ar-node", severity: "critical", metric: "node_offline", threshold: 30, scope: "node", enabled: true },
];
const alerts: any[] = [
  { id: "ae-1", rule_id: "ar-soc-temp-w", severity: "warning", state: "active", metric: "soc_temperature", value: 91.2, threshold: 90,
    node_id: "n-spark-2", started_at_ms: T0 - 11 * MIN },
  { id: "ae-2", rule_id: "ar-node", severity: "critical", state: "resolved", metric: "node_offline", value: 42, threshold: 30,
    node_id: "n-spark-2", started_at_ms: T0 - 3 * DAY, resolved_at_ms: T0 - 3 * DAY + 4 * MIN },
  { id: "ae-3", rule_id: "ar-gpu-temp-w", severity: "warning", state: "resolved", metric: "gpu_temperature", value: 81, threshold: 80,
    node_id: "n-spark-1", started_at_ms: T0 - 26 * HOUR, resolved_at_ms: T0 - 25 * HOUR, acked_at_ms: T0 - 25.5 * HOUR },
];

// ── бенчмарк ────────────────────────────────────────────────────────────────────────────────────────
const BENCH_METRICS: Record<string, { label: string; unit: string; higher_is_better: boolean }> = {
  decode_code: { label: "Decode, code", unit: "tok/s", higher_is_better: true },
  decode_prose: { label: "Decode, prose", unit: "tok/s", higher_is_better: true },
  accept_len: { label: "Accepted per step", unit: "tok", higher_is_better: true },
  conc_total: { label: "Parallel total", unit: "tok/s", higher_is_better: true },
  ttft_s: { label: "TTFT", unit: "s", higher_is_better: false },
  curve_peak: { label: "Curve peak", unit: "tok/s", higher_is_better: true },
  needle_pct: { label: "Needle", unit: "%", higher_is_better: true },
  complex_pct: { label: "Code tests", unit: "%", higher_is_better: true },
  gsm8k_pct: { label: "GSM8K", unit: "%", higher_is_better: true },
  ifeval_pct: { label: "IFEval", unit: "%", higher_is_better: true },
};
const curve = (peak: number) => [1, 2, 4, 8].map((c) => ({ conc: c, ttft_p50_ms: 130 * c ** 0.6, ttft_max_ms: 260 * c ** 0.7,
  per_stream_tps: peak / (c ** 0.55) / 1.6, itl_ms: 9 * c ** 0.45, total_tps: (peak / 1.6) * c ** 0.45 }));
const run = (m: any, daysAgo: number, metrics: Record<string, number>, peak: number) => ({
  id: rid("br"), model_id: m.id, model_name: m.name, status: "done", tests: ["decode", "curve", "needle", "complex", "gsm8k", "ifeval"],
  created_by: "demo", started_at_ms: T0 - daysAgo * DAY, finished_at_ms: T0 - daysAgo * DAY + 38 * MIN,
  context: { suite: 2, engine: m.engine, node: "spark-1", quantization: m.quant ?? "", kv_cache_dtype: m.kv_cache_dtype ?? "", draft_method: m.speculative?.method ?? "" },
  metrics, result: { curve: curve(peak) }, log: "",
});
const benchRuns: Record<string, any[]> = {
  "m-qwen": [run(models[0], 1, { decode_code: 121.4, decode_prose: 88.2, accept_len: 2.9, conc_total: 412, ttft_s: 1.9, curve_peak: 431, needle_pct: 100, complex_pct: 86, gsm8k_pct: 93.2, ifeval_pct: 80.1 }, 431),
    run(models[0], 8, { decode_code: 117.9, decode_prose: 86.5, accept_len: 2.8, conc_total: 398, ttft_s: 2.0, curve_peak: 420, needle_pct: 100, complex_pct: 83, gsm8k_pct: 92.8, ifeval_pct: 79.4 }, 420)],
  "m-oss": [run(models[2], 2, { decode_code: 52.3, decode_prose: 47.9, conc_total: 171, ttft_s: 3.4, curve_peak: 183, needle_pct: 100, complex_pct: 91, gsm8k_pct: 96.4, ifeval_pct: 84.7 }, 183)],
  "m-gemma": [run(models[3], 5, { decode_code: 24.8, decode_prose: 23.1, conc_total: 61, ttft_s: 5.8, curve_peak: 64, needle_pct: 50, complex_pct: 62, gsm8k_pct: 88.0, ifeval_pct: 78.2 }, 64)],
};
const activeBench: Record<string, any> = {};

// ── чат ─────────────────────────────────────────────────────────────────────────────────────────────
const REPLY_EN = "This is a **demo**: no model is running, and this answer is canned.\n\nIn a real setup the manager sends your message " +
  "straight to the engine container (vLLM or llama.cpp) on the node that serves the model, or through the LiteLLM gateway, " +
  "and streams the tokens back. You would see:\n\n- reasoning, for thinking models;\n- tokens per second and context usage;\n" +
  "- web search results, when 🌐 is on and your own SearXNG runs on the node.\n\n```python\nfrom openai import OpenAI\n" +
  "client = OpenAI(base_url=\"https://spark-1.local:8443/gateway/v1\", api_key=\"sk-…\")\nprint(client.chat.completions.create(\n" +
  "    model=\"qwen3\", messages=[{\"role\": \"user\", \"content\": \"Hello\"}]).choices[0].message.content)\n```";
const REPLY_RU = "Это **демо**: модель не запущена, ответ заготовлен.\n\nВ настоящей установке менеджер отправляет сообщение прямо в " +
  "контейнер движка (vLLM или llama.cpp) на узле модели или через шлюз LiteLLM и возвращает токены потоком. Вы бы увидели:\n\n" +
  "- рассуждения — у думающих моделей;\n- скорость в токенах в секунду и заполнение контекста;\n- результаты веб-поиска, если включён 🌐 и на узле работает свой SearXNG.";
function chatResponse(body: any): Response {
  const ru = (prefs().lang ?? (navigator.language.startsWith("ru") ? "ru" : "en")) === "ru";
  const text = ru ? REPLY_RU : REPLY_EN;
  const think = body?.reasoning && body.reasoning !== "off" ? (ru ? "Пользователь спрашивает в демо. Объясню, что происходит на самом деле." :
    "The user is trying the demo. I'll explain what would really happen.") : "";
  const parts = [...(think ? think.split(/(?<= )/).map((r) => ({ reasoning: r })) : []), ...text.split(/(?<= )/).map((c) => ({ content: c }))];
  const enc = new TextEncoder();
  const stream = new ReadableStream({
    async start(ctl) {
      if (body?.web_search) {
        ctl.enqueue(enc.encode(`data: ${JSON.stringify({ dgx_tool: { name: "web_search", query: "DGX Spark GB10 memory",
          results: [{ title: "Example result", url: "https://example.com/", snippet: "Search results appear here in the real setup." }] } })}\n\n`));
      }
      for (const p of parts) {
        await new Promise((r) => setTimeout(r, 28));
        ctl.enqueue(enc.encode(`data: ${JSON.stringify({ choices: [{ delta: p }] })}\n\n`));
      }
      ctl.enqueue(enc.encode(`data: ${JSON.stringify({ choices: [{ delta: {} }], usage: { prompt_tokens: 812, completion_tokens: parts.length } })}\n\n`));
      ctl.enqueue(enc.encode("data: [DONE]\n\n"));
      ctl.close();
    },
  });
  return new Response(stream, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

// ── маршрутизация ───────────────────────────────────────────────────────────────────────────────────
type H = (m: RegExpMatchArray, q: URLSearchParams, body: any) => any;
const err = (status: number, code: string, message: string) => ({ __status: status, error: { code, message } });
const demoOnly = () => err(403, "forbidden", "Demo: this action needs a real installation.");
const model = (id: string) => models.find((m) => m.id === id);

const UPD = () => ({ current: "0.4.2", enabled: true, locked: false, available: false, checked_at_ms: now() - 2 * HOUR,
  latest: { version: "0.4.2", url: "https://github.com/ruivanov-ordomachinum/aipossum-manager/releases", package: true },
  install: { supported: true } });
const routes_: [string, RegExp, H][] = [
  ["GET", /^\/auth\/me$/, () => me()],
  ["POST", /^\/auth\/login$/, () => ({ user: me() })],
  ["POST", /^\/auth\/logout$/, () => null],
  ["PATCH", /^\/auth\/me\/prefs$/, (_m, _q, b) => {
    const p = { ...prefs(), ...b }; for (const k of Object.keys(p)) if (p[k] == null) delete p[k];
    localStorage.setItem("demo.prefs", JSON.stringify(p)); return me();
  }],
  ["GET", /^\/about$/, () => ({ product: "AIPossum Manager (demo)", version: "0.4.4", commit: "demo", built_at: new Date(T0).toISOString(),
    gateway_image: "ghcr.io/berriai/litellm:v1.115.1", comfy_port: 8444, comfy_host: "spark-1.local" })],
  ["GET", /^\/updates$/, UPD],
  ["PATCH", /^\/updates$/, UPD],
  ["POST", /^\/updates\/check$/, () => ({ ...UPD(), checked_at_ms: now() })],
  ["POST", /^\/updates\/install$/, demoOnly],
  ["GET", /^\/cluster$/, clusterNow],
  ["GET", /^\/cluster\/history$/, (_m, q) => buckets(+q.get("from")!, +q.get("step_seconds")!, () => {
    const c = clusterNow(); return { gpu_util_avg: c.gpu_util_avg, mem_used: c.mem_used, tokens_per_sec: c.tokens_per_sec };
  })],
  ["GET", /^\/cluster\/history\/split$/, (_m, q) => split(q.get("metric")!, +q.get("from")!, +q.get("step_seconds")!)],
  ["GET", /^\/nodes$/, () => nodes.map((n) => ({ ...n, last_seen_ms: now() - 1200, telemetry: n.status === "offline" ? undefined : nodeTel(n, now()) }))],
  ["GET", /^\/nodes\/([^/]+)\/history$/, (m, q) => buckets(+q.get("from")!, +q.get("step_seconds")!, (t) => nodeTel(nodes.find((n) => n.id === m[1]), t))],
  ["POST", /^\/nodes$/, (_m, _q, b) => ({ node_id: rid("n"), pairing_code: "DEMO-7K2Q-9XWP-44MD-R8TA-1C", expires_ms: now() + 15 * MIN, name: b?.name })],
  ["POST", /^\/nodes\/([^/]+)\/repair$/, (m) => ({ node_id: m[1], pairing_code: "DEMO-RPR4-6TQA-11ZN-K3WX-8B", expires_ms: now() + 15 * MIN })],
  ["DELETE", /^\/nodes\/([^/]+)$/, demoOnly],
  ["POST", /^\/nodes\/([^/]+)\/agent\/update$/, demoOnly],
  ["GET", /^\/nodes\/([^/]+)\/network$/, (m) => ({ writable: true, interfaces: [
    { device: "enP7s7", type: "ethernet", state: "connected", connection: "Wired connection 1", method: "auto",
      addresses: [m[1] === "n-spark-1" ? "192.168.1.10/24" : "192.168.1.11/24"], gateway: "192.168.1.1", dns: ["192.168.1.1"], locked: "" },
    { device: "enp1s0f0np0", type: "ethernet", state: "connected", connection: "dgx-link", method: "manual",
      addresses: [m[1] === "n-spark-1" ? "10.10.10.1/30" : "10.10.10.2/30"], locked: "link" },
    { device: "wlP9s9", type: "wifi", state: "disconnected", locked: "" },
  ] })],
  ["POST", /^\/nodes\/([^/]+)\/network\/wifi\/scan$/, () => ({ networks: [
    { ssid: "Office", signal: 82, security: "WPA2" }, { ssid: "Expo-Hall-5G", signal: 64, security: "WPA2" }, { ssid: "Guest", signal: 40, security: "" },
  ] })],
  ["POST", /^\/nodes\/([^/]+)\/network\/(wifi|ipv4)$/, demoOnly],
  ["GET", /^\/models$/, () => models],
  ["POST", /^\/models$/, (_m, _q, b) => {
    const m = { id: rid("m"), status: "validated", task: "chat", node_ids: [], relocation_policy: "migrate", updated_at_ms: now(),
      weights: { source_kind: "hf", hf: { repo: "example/model" }, size_bytes: 8 * GiB }, budget_bytes: 16 * GiB, ...b };
    models.push(m); transitions[m.id] = []; return m;
  }],
  ["PATCH", /^\/models\/([^/]+)$/, (m, _q, b) => Object.assign(model(m[1]), b)],
  ["DELETE", /^\/models\/([^/]+)$/, (m) => {
    const i = models.findIndex((x) => x.id === m[1]);
    if (models[i]?.status === "serving") return err(409, "conflict", "Stop the model first.");
    models.splice(i, 1); return op("model.delete", { model_id: m[1] }, 500);
  }],
  ["POST", /^\/models\/([^/]+)\/start$/, (m) => startModel(model(m[1]))],
  ["POST", /^\/models\/([^/]+)\/stop$/, (m) => stopModel(model(m[1]), "stop", (x) => { setStatus(x, "stopped", "stop by operator"); x.node_ids = []; })],
  ["POST", /^\/models\/([^/]+)\/restart$/, (m) => stopModel(model(m[1]), "restart", (x) => startModel(x, x.placement_node_id))],
  ["POST", /^\/models\/([^/]+)\/replicas$/, (m, _q, b) => {
    const src = model(m[1]);
    const r = { ...src, id: rid("m"), name: `${src.name}@${nodeName(b.node_id)}`, replica_of: src.id, replicas: undefined, status: "validated", node_ids: [] };
    models.push(r); (src.replicas ??= []).push(r.id); transitions[r.id] = [];
    if (b.start) startModel(r, b.node_id);
    return r;
  }],
  ["GET", /^\/models\/([^/]+)\/fit$/, (m) => {
    const x = model(m[1]); const nid = x.placement_node_id ?? "n-spark-1";
    const free = MEM - usedOn(nid) - 7.5 * GiB + (x.node_ids?.includes(nid) && ["serving", "loading", "queued"].includes(x.status) ? x.budget_bytes : 0);
    const ratio = x.budget_bytes / Math.max(1, free);
    return { estimated_bytes: x.budget_bytes, available_bytes: free, capacity_bytes: MEM, fit_ratio: ratio, verdict: ratio < 0.85 ? "fit" : ratio <= 1 ? "tight" : "nofit" };
  }],
  ["GET", /^\/models\/([^/]+)\/metrics$/, (m) => modelMetrics(model(m[1]), now())],
  ["GET", /^\/models\/([^/]+)\/history$/, (m, q) => buckets(+q.get("from")!, +q.get("step_seconds")!, (t) => modelMetrics(model(m[1]), t) as any)],
  ["GET", /^\/models\/([^/]+)\/latency$/, (m, q) => {
    const x = model(m[1]); if (x.status !== "serving") return { window_s: +q.get("window_s")! };
    const h = (p50: number, p95: number) => ({ count: 420, p50_ms: p50, p95_ms: p95,
      buckets: [25, 50, 100, 250, 500, 1000, 2500, null].map((le, i) => ({ le_ms: le, count: Math.round(420 * [0.02, 0.08, 0.3, 0.6, 0.85, 0.96, 0.995, 1][i]) })) });
    return { window_s: +q.get("window_s")!, ttft: h(160, 480), tpot: h(11, 16), queue: h(2, 40), e2e: h(2400, 9100) };
  }],
  ["GET", /^\/models\/([^/]+)\/transitions$/, (m) => transitions[m[1]] ?? []],
  ["GET", /^\/models\/([^/]+)\/requests$/, (m) => reqs.filter((r) => r.model_id === m[1]).slice(0, 20)],
  ["GET", /^\/models\/([^/]+)\/logs$/, (m) => {
    const x = model(m[1]);
    return { node_id: x.placement_node_id ?? "", ts_ms: now(), found: x.status === "serving", container_status: x.status === "serving" ? "running" : undefined,
      command: x.engine.startsWith("vllm") ? `vllm serve /models/${x.name} --port 8000 ${(x.extra_args ?? []).join(" ")}` : undefined,
      text: x.status === "serving" ? "INFO  Starting vLLM API server on http://0.0.0.0:8000\nINFO  Loading weights took 41.2 s\nINFO  Capturing CUDA graphs: 100%\nINFO  Application startup complete.\nINFO  \"POST /v1/chat/completions HTTP/1.1\" 200 OK\n" : "" };
  }],
  ["POST", /^\/models\/([^/]+)\/chat$/, () => ({ __raw: true })],
  ["GET", /^\/models\/([^/]+)\/bench$/, (m) => {
    const x = model(m[1]);
    return { tests: ["decode", "prefill", "stall", "conc", "curve", "needle", "tools", "complex", "hardcore", "sanity", "gsm8k", "mmlu_pro", "ifeval"],
      default_tests: ["decode", "prefill", "conc", "needle"], load_tests: ["conc", "stall", "hardcore", "curve"], protected: !!x.protected,
      runs: [...(activeBench[x.id] ? [activeBench[x.id]] : []), ...(benchRuns[x.id] ?? [])], regressions: [], active: activeBench[x.id] ?? null, suite: 2, metrics: BENCH_METRICS };
  }],
  ["POST", /^\/models\/([^/]+)\/bench$/, (m, _q, b) => {
    const x = model(m[1]);
    const r: any = { id: rid("br"), model_id: x.id, model_name: x.name, status: "running", tests: b.tests, created_by: "demo",
      started_at_ms: now(), context: { suite: 2, engine: x.engine }, metrics: {}, log: "demo: starting…\n" };
    activeBench[x.id] = r;
    const lines = ["warming up", "decode: code 118.2 tok/s", "decode: prose 87.0 tok/s", "prefill 40k tokens: 2.1 s", "needle at 90%: found"];
    let i = 0;
    const tm = setInterval(() => {
      if (r.status !== "running") { clearInterval(tm); return; }
      r.log += lines[i] + "\n"; i++;
      if (i >= lines.length) {
        clearInterval(tm); r.status = "done"; r.finished_at_ms = now();
        r.metrics = { decode_code: 118.2, decode_prose: 87.0, ttft_s: 2.1, needle_pct: 100 };
        (benchRuns[x.id] ??= []).unshift(r); delete activeBench[x.id];
      }
    }, 1500);
    return r;
  }],
  ["GET", /^\/bench\/runs\/([^/]+)$/, (m) => Object.values(activeBench).find((r) => r.id === m[1]) ?? Object.values(benchRuns).flat().find((r) => r.id === m[1])],
  ["DELETE", /^\/bench\/runs\/([^/]+)$/, (m) => { for (const [k, r] of Object.entries(activeBench)) if (r.id === m[1]) { r.status = "cancelled"; delete activeBench[k]; } return null; }],
  ["GET", /^\/bench\/latest$/, () => Object.values(benchRuns).map((rs) => rs[0])],
  ["GET", /^\/requests$/, (_m, q) => {
    let items = reqs.slice();
    const key = q.get("key"), before = q.get("before"), mid = q.get("model_id");
    if (key) items = items.filter((r) => r.key === key);
    if (mid) items = items.filter((r) => r.model_id === mid);
    if (before) items = items.filter((r) => r.ts_ms < +before);
    const lim = +(q.get("limit") ?? 50);
    const page = items.slice(0, lim);
    return { items: page, next_before: items.length > lim ? page[page.length - 1].ts_ms : null,
      keys: keys.map((k) => ({ key: k.name, n: reqs.filter((r) => r.key === k.name).length })),
      summary: { requests: items.length, errors: items.filter((r) => r.status !== "ok").length,
        tokens_in: items.reduce((s, r) => s + r.tokens_in, 0), tokens_out: items.reduce((s, r) => s + r.tokens_out, 0) } };
  }],
  ["GET", /^\/operations$/, () => operations.slice(0, 50)],
  ["POST", /^\/operations\/([^/]+)\/cancel$/, (m) => { const o = operations.find((x) => x.id === m[1]); if (o) o.status = "cancelled"; return o; }],
  ["GET", /^\/engines$/, () => engines],
  ["POST", /^\/engines\/([^/]+)\/([^/]+)\/install$/, (m, _q, b) => {
    const e = engines.find((x) => x.engine === m[1] && x.version === m[2]);
    return op("env.install", { env_id: `${m[1]}:${m[2]}`, node_ids: b.node_ids }, 6000, () => { if (e) e.nodes = [...new Set([...(e.nodes ?? []), ...b.node_ids])]; },
      ["pulling image", "extracting layers", "verifying digest"]);
  }],
  ["DELETE", /^\/engines\/([^/]+)\/([^/]+)\/uninstall$/, demoOnly],
  ["DELETE", /^\/engines\/([^/]+)\/([^/]+)$/, demoOnly],
  ["GET", /^\/weights$/, () => ({ roots: ["/home/user/models"], cache_dir: "/home/user/models/hub", entries: weightsEntries(), operations: [],
    comfy: { models_dir: "/home/user/comfyui/models", workflows: [] }, gguf_files: [],
    scans: nodes.map((n) => ({ node_id: n.id, node_name: n.name, scanned_at_ms: now() - 20 * MIN, truncated: false })) })],
  ["POST", /^\/weights\/scan$/, () => ({ operation_ids: [] })],
  ["POST", /^\/weights\/fetch$/, (_m, _q, b) => op("weights.fetch", b, 8000, undefined, ["resolving", "downloading", "checking sha256"])],
  ["DELETE", /^\/weights$/, demoOnly],
  ["PUT", /^\/weights\/comfy$/, (_m, _q, b) => b],
  ["GET", /^\/alerts\/rules$/, () => rules],
  ["PATCH", /^\/alerts\/rules\/([^/]+)$/, (m, _q, b) => Object.assign(rules.find((r) => r.id === m[1]), b)],
  ["GET", /^\/alerts\/events$/, (_m, q) => { const s = q.get("state"); return s ? alerts.filter((a) => a.state === s) : alerts; }],
  ["POST", /^\/alerts\/events\/([^/]+)\/ack$/, (m) => Object.assign(alerts.find((a) => a.id === m[1]), { state: "acknowledged", acked_at_ms: now() })],
  ["GET", /^\/hf\/tokens$/, () => [{ id: "t-1", name: "hf-main", hosts: ["huggingface.co"], rotated_at_ms: T0 - 20 * DAY }]],
  ["POST", /^\/hf\/tokens$/, demoOnly],
  ["GET", /^\/hf\/resolve$/, (_m, q) => ({ repo: q.get("repo"), revision: "main", commit: "0000000", gated: false, private: false, mode: q.get("mode") ?? "snapshot",
    size_bytes: 16.4 * GiB, has_safetensors: true, files: [{ name: "model-00001-of-00002.safetensors", size_bytes: 8.2 * GiB }, { name: "model-00002-of-00002.safetensors", size_bytes: 8.2 * GiB }],
    gguf: [], config: { architectures: ["Qwen3ForCausalLM"], model_type: "qwen3" } })],
  ["GET", /^\/access-keys$/, () => []],
  ["POST", /^\/access-keys$/, demoOnly],
  ["GET", /^\/gateway\/models$/, () => Object.values(published).map((p) => ({ ...p, published: true }))],
  ["POST", /^\/gateway\/models$/, (_m, _q, b) => { published[b.name] = { name: b.name, model_id: b.model_id }; return { ...published[b.name], published: true }; }],
  ["DELETE", /^\/gateway\/models\/([^/]+)$/, (m) => { delete published[decodeURIComponent(m[1])]; return null; }],
  ["GET", /^\/gateway\/routes$/, () => routes],
  ["POST", /^\/gateway\/routes$/, (_m, _q, b) => { const r = { id: rid("r"), ...b, updated_at_ms: now() }; routes.push(r); return r; }],
  ["DELETE", /^\/gateway\/routes\/([^/]+)$/, (m) => { routes.splice(routes.findIndex((r) => r.id === decodeURIComponent(m[1])), 1); return null; }],
  ["GET", /^\/gateway\/keys$/, () => keys],
  ["POST", /^\/gateway\/keys$/, (_m, _q, b) => { const k = { id: rid("k"), name: b.name, scopes: b.scopes, hint: "sk-…demo", created_at_ms: now(), created_by: "demo" };
    keys.push(k); return { ...k, key: "sk-demo-not-a-real-key" }; }],
  ["POST", /^\/gateway\/keys\/([^/]+)\/rotate$/, (m) => { const k = keys.find((x) => x.id === decodeURIComponent(m[1])); return { ...k, key: "sk-demo-not-a-real-key" }; }],
  ["DELETE", /^\/gateway\/keys\/([^/]+)$/, (m) => { keys.splice(keys.findIndex((k) => k.id === decodeURIComponent(m[1])), 1); return null; }],
  ["GET", /^\/users$/, () => users],
  ["POST", /^\/users$/, (_m, _q, b) => { const u = { id: rid("u"), source: "local", ...b, password: undefined }; users.push(u); return u; }],
  ["PATCH", /^\/users\/([^/]+)$/, (m, _q, b) => Object.assign(users.find((u) => u.id === m[1]), { ...b, password: undefined })],
  ["DELETE", /^\/users\/([^/]+)$/, (m) => { users.splice(users.findIndex((u) => u.id === m[1]), 1); return null; }],
];

function handle(method: string, url: URL, body: any): Response | null {
  const path = url.pathname.replace(/^.*\/api\/v1/, "");
  for (const [mm, re, h] of routes_) {
    if (mm !== method) continue;
    const m = path.match(re);
    if (!m) continue;
    const out = h(m, url.searchParams, body);
    if (out && out.__raw) return chatResponse(body);
    if (out == null) return new Response(null, { status: 204 });
    const status = out.__status ?? 200;
    if (out.__status) delete out.__status;
    return new Response(JSON.stringify(out), { status, headers: { "Content-Type": "application/json" } });
  }
  console.warn("[demo] no mock for", method, path);
  return new Response(JSON.stringify(method === "GET" ? [] : { error: { code: "forbidden", message: "Demo: not available." } }),
    { status: method === "GET" ? 200 : 403, headers: { "Content-Type": "application/json" } });
}

const realFetch = window.fetch.bind(window);
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(typeof input === "string" ? input : input instanceof URL ? input.href : input.url, location.href);
  if (!url.pathname.includes("/api/v1/") && !url.pathname.endsWith("/healthz")) return realFetch(input, init);
  const method = (init?.method ?? "GET").toUpperCase();
  let body: any;
  try { body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined; } catch { body = undefined; }
  await new Promise((r) => setTimeout(r, 60));
  return handle(method, url, body)!;
};

// Загрузка пакета обновления (XHR) — в демо недоступна.
const RealXHR = window.XMLHttpRequest;
class DemoXHR extends RealXHR {
  private demoUrl = "";
  open(method: string, url: string | URL, ...rest: any[]) { this.demoUrl = String(url); (super.open as any)(method, url, ...rest); }
  send(b?: any) {
    if (this.demoUrl.includes("/api/v1/")) { setTimeout(() => this.onerror?.(new ProgressEvent("error")), 100); return; }
    super.send(b);
  }
}
window.XMLHttpRequest = DemoXHR as any;
