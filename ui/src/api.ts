
import { locale, tr, trMsg, type Lang } from "./i18n";
import { localize } from "./messages";
// Клиент REST /api/v1 (openapi.yaml). Аутентификация UI — session-cookie dgx_session (same-origin).

export type Role = "viewer" | "operator" | "admin";
export interface User {
  id: string; username: string; display_name?: string; role: Role;
  source: "local" | "oidc"; disabled?: boolean; last_login_ms?: number;
  prefs?: UserPrefs;
}
/** Настройки интерфейса в профиле; нет поля — тема системы, язык браузера. */
export interface UserPrefs { theme?: "light" | "dark" | "system"; lang?: Lang }
export interface Node {
  id: string; name: string; status: "online" | "degraded" | "offline"; address?: string;
  last_seen_ms?: number; paired_at_ms?: number; agent_version?: string; gpu_capability?: string;
  driver_version?: string; mem_total_bytes?: number; is_cp?: boolean; tags?: string[];
  telemetry?: NodeTelemetry; agent_update?: AgentUpdate;
}
/** У менеджера другая версия агента, чем на узле; can=false — агент не умеет обновить себя (note — почему). */
export interface AgentUpdate {
  version: string; can: boolean; note?: string; error?: string;
  running?: { operation_id: string; message?: string; progress_pct?: number };
}
/** Последняя телеметрия агента (нет у offline-узла). */
export interface NodeTelemetry {
  ts_ms?: number; gpu_utilization_percent?: number; gpu_temperature?: number; soc_temperature?: number;
  memory_used?: number; memory_total?: number; swap_used?: number; disk_used?: number; disk_total?: number;
  nvme_temperature?: number; power_usage?: number; power_limit?: number; power_brake_reason?: string;
  env_overhead_pct?: number; mem_used_unmanaged?: number; cpu_utilization_percent?: number; load1?: number;
}
export interface Cluster {
  cluster_id: string; nodes_total: number; nodes_online: number; models_serving?: number; models_active?: number;
  alerts_active?: number; mem_used?: number; mem_total?: number; gpu_util_avg?: number; cpu_util_avg?: number; power_w?: number;
  temp_max_c?: number; disk_used?: number; disk_total?: number; ttft_p95_ms?: number; cache_hit_avg?: number;
  tokens_per_sec?: number; ts_ms?: number;
}
/** Ряд разбивки «Нагрузка кластера»: узел или модель на узле (key = node_id | model_id@node_id). */
export interface SplitSeries { key: string; node_id: string; node: string; model_id?: string; model?: string; sensor?: "gpu" | "soc" }
export type SplitMetric = "gpu" | "cpu" | "mem" | "temp" | "power" | "tps";
/** Точка истории: ts_ms + поля (нет точки — поля нет). */
export type Bucket = { ts_ms: number } & Record<string, number | undefined>;
export type ModelStatus = "draft" | "validated" | "queued" | "needs_relocation" | "loading" | "serving" | "idle" | "stopped" | "error";
export interface Mount { source: string; target: string; read_only?: boolean }
export interface Model {
  id: string; name: string; display_name?: string; status: ModelStatus; task: string; engine: string;
  context_length?: number; n_parallel?: number; kv_cache_bytes?: number; kv_cache_dtype?: string;
  chat_template?: string; speculative?: Record<string, unknown>; sampling?: Sampling | null; extra_args?: string[]; mounts?: Mount[];
  env?: Record<string, string>; aliases?: string[]; budget_bytes?: number; node_ids?: string[];
  serving_port?: number; error?: string; updated_at_ms?: number; protected?: boolean;
  quant?: string; batch_size?: number; n_gpu_layers?: number; placement_node_id?: string;
  relocation_policy?: "migrate" | "stop"; progress?: { pct: number; message: string; raw?: string };   // raw — исходное сообщение, если переведено
  stopping?: { action: "stop" | "restart" | "reload"; since_ms: number };   // агент ещё не подтвердил, status прежний
  replica_of?: string; replicas?: string[];
  weights: Weights;
}
export interface Weights {
  source_kind: "local" | "hf" | "url"; local_path?: string; size_bytes?: number; sha256?: string;
  hf?: { repo: string; file?: string; revision?: string; token_name?: string; mode?: "file" | "snapshot" };
  url?: { url: string; sha256?: string };
  cache_path?: string; downloaded_at_ms?: number;
}
export interface HfToken { id: string; name: string; hosts: string[]; rotated_at_ms?: number }
export interface HfResolve {
  repo: string; revision: string; commit?: string; gated: boolean; private: boolean; mode: string; size_bytes: number;
  has_safetensors: boolean; files: { name: string; size_bytes: number }[]; gguf: { name: string; size_bytes: number }[];
  config?: { architectures?: string[]; model_type?: string; vocab_size?: number; hidden_size?: number };
}
/** speculative.draft — источник весов драфт-модели (как у основных весов, без URL). */
export interface Draft {
  source_kind: "local" | "hf"; local_path?: string; size_bytes?: number; cache_path?: string;
  hf?: { repo: string; revision?: string; token_name?: string; mode?: string; file?: string };
}
export interface LatencyHist { count: number; p50_ms?: number; p95_ms?: number; buckets: { le_ms: number | null; count: number }[] }
export interface Latency { window_s: number; ttft?: LatencyHist; tpot?: LatencyHist; queue?: LatencyHist; e2e?: LatencyHist }
export interface ModelLogs {
  node_id: string; ts_ms: number; found: boolean; text: string; container_status?: string; started_at?: string;
  command?: string; mounts?: string[];
}
export interface GatewayKey {
  id: string; name: string; hint?: string; scopes: string[]; created_at_ms?: number; rotated_at_ms?: number;
  expires_at_ms?: number; last_used_at_ms?: number; blocked?: boolean; spend?: number; created_by?: string;
}
export interface RouteTarget { name: string; weight: number; order?: number }
export interface GatewayRoute { id: string; alias: string; targets: RouteTarget[]; updated_at_ms?: number }
export interface GatewayKeyCreated { id?: string; name: string; scopes: string[]; key: string }
export interface GatewayModel { name: string; model_id: string; published: boolean; aliases?: string[] }
export interface Engine { engine: string; version: string; env_id: string; image?: string; status: string; nodes?: string[]; source?: string; failed?: { node_id: string; error?: string }[];
  installing?: EnvInstalling[] }
/** Идущая установка окружения на узел: процент и сообщение агента, время последнего отчёта. */
export interface EnvInstalling { operation_id: string; node_id: string; status: string; progress_pct?: number; message?: string;
  progress_ms?: number; started_at_ms: number }
export interface ModelMetrics {
  model_id: string; ts_ms: number; status: string; uptime_ms?: number;
  ttft_p95_ms?: number; ttft_p50_ms?: number; itl_ms?: number; tokens_per_sec?: number; prompt_tokens_per_sec?: number;
  queue_depth?: number; active_requests?: number; cache_hit_rate?: number; kv_cache_usage?: number;
  spec_acceptance?: number; requests_total?: number; errors_total?: number;
}
export interface Fit { estimated_bytes: number; available_bytes: number; capacity_bytes?: number; fit_ratio: number; verdict: "fit" | "tight" | "nofit" }
export interface Transition { ts_ms: number; from_status: string; to_status: string; reason: string }
export interface Operation {
  id: string; kind: string; status: string; error?: string; result?: { progress_pct?: number; message?: string };
  payload?: Record<string, unknown>; created_at_ms?: number; finished_at_ms?: number;
}
export interface WeightsEntry {
  node_id: string; node_name: string; path: string; kind: "dir" | "gguf" | "hf" | "url" | "comfy"; format?: string;
  size_bytes: number; complete: boolean; mtime_ms?: number; repo?: string; revision?: string;
  used_by: { id: string; name: string; role: string }[];
  category?: string; used_in?: string[];                 // comfy
}
export interface ComfyModelRef { name: string; directory: string; url: string }
export interface ComfyWorkflowView {
  node_id: string; node_name: string; name: string; uses: string[]; missing: ComfyModelRef[]; unknown: string[];
}
export interface WeightsLibrary {
  roots: string[]; cache_dir: string; entries: WeightsEntry[]; operations: Operation[];
  comfy?: { models_dir: string; workflows: ComfyWorkflowView[] };
  gguf_files?: { node_id: string; node_name: string; path: string; repo?: string; size_bytes: number }[];
  scans: { node_id: string; node_name: string; scanned_at_ms: number; truncated: boolean }[];
}
/** Сеть узла (NetworkManager через агента). locked: link — прямой линк (не меняется), cp — через него агент связан с CP. */
export interface NetIface {
  device: string; type: string; state: string; connection?: string; method?: string; addresses?: string[];
  gateway?: string; dns?: string[]; ssid?: string; hwaddr?: string; locked?: "link" | "cp" | "";
}
export interface WifiNet { ssid: string; signal: number; security?: string; in_use?: boolean }
export interface NetApplied { checkpoint: string; rollback_s: number; interface?: NetIface }
export interface PairingTicket { node_id: string; pairing_code: string; expires_ms: number }

export interface ModelRequest {
  request_id: string; ts_ms: number; model_id: string; tokens_in?: number; tokens_out?: number;
  ttft_ms?: number; latency_ms?: number; status: "ok" | "abort";
  model_name?: string; key?: string; team?: string; client_ip?: string; error?: string;
}
export interface RequestPage {
  items: ModelRequest[]; next_before?: number | null; keys: { key: string; n: number }[];
  summary: { requests: number; errors: number; tokens_in: number; tokens_out: number };
}
export interface BenchRun {
  id: string; model_id: string; model_name: string; status: "running" | "done" | "failed" | "cancelled"; tests: string[];
  conc?: number; created_by?: string; started_at_ms?: number; finished_at_ms?: number; error?: string;
  context: Record<string, string | number | Record<string, unknown>>; metrics: Record<string, number>;
  result?: Record<string, unknown> | null; log?: string;
  metric_runs?: Record<string, { id: string; started_at_ms?: number }>;
}
export interface BenchRegression { metric: string; label: string; unit: string; now: number; usual: number; change: number; points: boolean; since: string[] }
export interface BenchHistory {
  tests: string[]; default_tests: string[]; load_tests: string[]; protected: boolean; runs: BenchRun[];
  regressions: BenchRegression[]; active: BenchRun | null; suite?: number;
  metrics: Record<string, { label: string; unit: string; higher_is_better: boolean }>;
}
export type Severity = "info" | "warning" | "critical";
export interface AlertRule { id: string; severity: Severity; metric: string; threshold: number; scope: string; enabled: boolean }
export interface AlertEvent {
  id: string; rule_id?: string; severity: Severity; state: "active" | "acknowledged" | "resolved"; metric: string;
  value: number; threshold: number; node_id?: string; model_id?: string; started_at_ms: number; acked_at_ms?: number; resolved_at_ms?: number;
}

export class ApiError extends Error {
  constructor(public status: number, public code: string, message: string, public details?: Record<string, unknown>) {
    super(message);
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(`/api/v1${path}`, {
    method,
    credentials: "same-origin",
    headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (r.status === 204) return undefined as T;
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const e = data?.error ?? {};
    throw new ApiError(r.status, e.code ?? "internal", e.message ? trMsg(e.message) : `HTTP ${r.status}`, localize(e.details, trMsg, true) as ApiError["details"]);
  }
  return localize(data, trMsg) as T;
}

export interface Sampling {
  temperature?: number; top_p?: number; top_k?: number; min_p?: number; repetition_penalty?: number;
  max_tokens?: number; reasoning?: string;
}
export const REASONING: [string, string][] = [["off", tr("выкл")], ["on", tr("вкл")], ...["minimal", "low", "medium", "high", "xhigh", "max"].map((l) => [l, tr("уровень: {0}", l)] as [string, string])];
export type ChatMsg = { role: "system" | "user" | "assistant"; content: string };
export type ChatTool = { name: string; query: string; results?: { title: string; url: string; snippet: string }[] | null; error?: string | null };
export type ChatDelta = { content?: string; reasoning?: string; tool?: ChatTool; usage?: { prompt_tokens?: number; completion_tokens?: number } };

/** Тестовый чат: POST /models/{id}/chat, поток SSE движка → onDelta на каждый фрагмент. */
async function chatStream(id: string, body: { messages: ChatMsg[]; max_tokens: number; temperature?: number; top_p?: number; top_k?: number; reasoning?: string; via?: "engine" | "gateway"; web_search?: boolean },
  onDelta: (d: ChatDelta) => void, signal?: AbortSignal): Promise<void> {
  const r = await fetch(`/api/v1/models/${id}/chat`, {
    method: "POST", credentials: "same-origin", signal,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!r.ok || !r.body) {
    const e = (await r.json().catch(() => ({})))?.error ?? {};
    throw new ApiError(r.status, e.code ?? "internal", e.message ? trMsg(e.message) : `HTTP ${r.status}`, localize(e.details, trMsg, true) as ApiError["details"]);
  }
  const rd = r.body.getReader();
  const dec = new TextDecoder();
  let buf = "";
  for (;;) {
    const { done, value } = await rd.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const line = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (!line.startsWith("data:")) continue;
      const data = line.slice(5).trim();
      if (data === "[DONE]") return;
      let j: { choices?: { delta?: Record<string, string> }[]; usage?: ChatDelta["usage"]; error?: { message?: string }; dgx_tool?: ChatTool };
      try { j = JSON.parse(data); } catch { continue; }
      if (j.dgx_tool) { onDelta({ tool: localize(j.dgx_tool, trMsg) as ChatTool }); continue; }
      if (j.error) throw new ApiError(502, "engine", j.error.message ? trMsg(j.error.message) : tr("ошибка движка"));
      const d = j.choices?.[0]?.delta ?? {};
      const reasoning = d.reasoning_content ?? d.reasoning;
      if (d.content || reasoning) onDelta({ content: d.content || undefined, reasoning: reasoning || undefined });
      if (j.usage) onDelta({ usage: j.usage });
    }
  }
}

/** Сборка CP — подвал UI и сверка версий агентов на странице «Узлы». */
export interface About { product: string; version: string; commit: string | null; built_at: string | null; gateway_image: string | null;
  comfy_port?: number | null; comfy_host?: string | null }
/** Ключ агента к ComfyUI (Bearer dgxk_…); key — только в ответе на создание. */
export interface AccessKey { id: string; name: string; scope: "comfyui"; prefix: string; owner: string; created_at_ms: number;
  expires_at_ms: number | null; last_used_at_ms: number | null; key?: string }
/** Адрес ComfyUI модели за прокси менеджера (свой HTTPS-порт на том же хосте, что дашборд). */
export const comfyUrl = (about: About | null | undefined, name: string) =>
  about?.comfy_port ? `https://${about.comfy_host || location.hostname}:${about.comfy_port}/${name}/` : null;
export const isComfy = (engine?: string) => !!engine?.startsWith("comfyui");

/** Агент собран из того же коммита, что CP? Агент докладывает «версия+коммит»; без коммита (старый агент, dev) — не судим. */
export function agentMismatch(agentVersion: string | null | undefined, about: About | null): boolean {
  if (!agentVersion || !about?.commit) return false;
  const c = agentVersion.split("+")[1];
  return c !== about.commit;          // без «+коммит» (0.1.0-dev) — собран без метки версии, тоже не та сборка
}

/** Новая версия менеджера: итог последней проверки выпусков на GitHub. */
export interface Updates {
  current: string; enabled: boolean; locked: boolean; available: boolean; checked_at_ms?: number; error?: string;
  latest?: { version: string; url: string; published_at?: string; notes?: string; package?: boolean };
  install: ManagerInstall;
}
/** Обновление менеджера кнопкой: идущее или последнее. supported=false — установка не из пакета (reason — почему). */
export interface ManagerInstall {
  supported: boolean; reason?: string; from?: string; to?: string; source?: "github" | "file"; step?: string;
  phase?: "downloading" | "verifying" | "unpacking" | "confirm" | "starting" | "installing" | "rolling_back" | "done" | "rolled_back" | "failed" | "cancelled";
  progress_pct?: number; error?: string; restart_gateway?: boolean; started_at_ms?: number; finished_at_ms?: number;
}
/** Файл пакета целиком в теле запроса; XHR — ради хода загрузки (у fetch его нет). */
function putFile(f: File, onPct: (p: number) => void): Promise<void> {
  return new Promise((ok, no) => {
    const x = new XMLHttpRequest();
    x.open("PUT", `/api/v1/updates/files/${encodeURIComponent(f.name)}`);
    x.upload.onprogress = (e) => { if (e.lengthComputable) onPct(Math.floor(e.loaded * 100 / e.total)); };
    x.onerror = () => no(new Error(tr("связь прервалась")));
    x.onload = () => {
      if (x.status < 300) return ok();
      let e: { code?: string; message?: string } = {};
      try { e = JSON.parse(x.responseText).error ?? {}; } catch { /* не JSON */ }
      no(new ApiError(x.status, e.code ?? "internal", e.message ?? `HTTP ${x.status}`));
    };
    x.send(f);
  });
}

export const api = {
  updates: () => call<Updates>("GET", "/updates"),
  setUpdateCheck: (enabled: boolean) => call<Updates>("PATCH", "/updates", { enabled }),
  checkUpdates: () => call<Updates>("POST", "/updates/check"),
  installUpdate: (b: { file?: string; restart_gateway?: boolean }) => call<Updates>("POST", "/updates/install", b),
  cancelUpdate: () => call<Updates>("DELETE", "/updates/install"),
  uploadUpdate: putFile,
  chat: chatStream,
  about: () => call<About>("GET", "/about"),
  login: (username: string, password: string) =>
    call<{ user: User }>("POST", "/auth/login", { username, password }),
  logout: () => call<void>("POST", "/auth/logout"),
  me: () => call<User>("GET", "/auth/me"),
  setPrefs: (p: { theme?: UserPrefs["theme"] | null; lang?: UserPrefs["lang"] | null }) =>
    call<User>("PATCH", "/auth/me/prefs", p),
  nodes: () => call<Node[]>("GET", "/nodes"),
  createNode: (name: string) => call<PairingTicket>("POST", "/nodes", { name }),
  deleteNode: (id: string) => call<unknown>("DELETE", `/nodes/${id}`),
  repairNode: (id: string) => call<PairingTicket>("POST", `/nodes/${id}/repair`),
  updateAgent: (id: string) => call<Operation>("POST", `/nodes/${id}/agent/update`),
  network: (id: string) => call<{ interfaces: NetIface[]; writable: boolean }>("GET", `/nodes/${id}/network`),
  wifiScan: (id: string, device: string) =>
    call<{ networks: WifiNet[] }>("POST", `/nodes/${id}/network/wifi/scan?device=${encodeURIComponent(device)}`),
  wifiConnect: (id: string, b: { device: string; ssid: string; password?: string; force?: boolean }) =>
    call<NetApplied>("POST", `/nodes/${id}/network/wifi`, b),
  setIpv4: (id: string, b: { device: string; method: "auto" | "manual"; address?: string; gateway?: string; dns?: string[]; force?: boolean }) =>
    call<NetApplied>("POST", `/nodes/${id}/network/ipv4`, b),
  networkConfirm: (id: string, checkpoint: string) => call<unknown>("POST", `/nodes/${id}/network/confirm`, { checkpoint }),
  networkRollback: (id: string, checkpoint: string) => call<unknown>("POST", `/nodes/${id}/network/rollback`, { checkpoint }),
  models: () => call<Model[]>("GET", "/models"),
  createModel: (m: Record<string, unknown>) => call<Model>("POST", "/models", m),
  updateModel: (id: string, patch: Record<string, unknown>) => call<Model>("PATCH", `/models/${id}`, patch),
  deleteModel: (id: string) => call<Operation>("DELETE", `/models/${id}`),
  startModel: (id: string) => call<Operation>("POST", `/models/${id}/start`, {}),
  createReplica: (id: string, node_id: string, start = false) => call<Model>("POST", `/models/${id}/replicas`, { node_id, start }),
  stopModel: (id: string) => call<Operation>("POST", `/models/${id}/stop`),
  restartModel: (id: string) => call<Operation>("POST", `/models/${id}/restart`),
  fit: (id: string) => call<Fit>("GET", `/models/${id}/fit`),
  metrics: (id: string) => call<ModelMetrics>("GET", `/models/${id}/metrics`),
  requests: (id: string, limit = 20) => call<ModelRequest[]>("GET", `/models/${id}/requests?limit=${limit}`),
  allRequests: (q: Record<string, string | number | undefined>) =>
    call<RequestPage>("GET", "/requests?" + new URLSearchParams(
      Object.entries(q).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, String(v)])).toString()),
  transitions: (id: string) => call<Transition[]>("GET", `/models/${id}/transitions?limit=20`),
  operations: () => call<Operation[]>("GET", "/operations?limit=50"),
  engines: () => call<Engine[]>("GET", "/engines"),
  cancelOperation: (id: string, reason?: string) => call<unknown>("POST", `/operations/${id}/cancel`, reason ? { reason } : {}),
  installEngine: (engine: string, version: string, node_ids: string[], extra: { image?: string; source?: "pull" | "build" } = {}) =>
    call<Operation>("POST", `/engines/${engine}/${version}/install`, { node_ids, ...extra }),
  weights: () => call<WeightsLibrary>("GET", "/weights"),
  scanWeights: (node_id?: string) => call<{ operation_ids: string[] }>("POST", "/weights/scan", node_id ? { node_id } : {}),
  fetchWeights: (body: Record<string, unknown>) => call<Operation>("POST", "/weights/fetch", body),
  setComfyDir: (models_dir: string) => call<{ models_dir: string }>("PUT", "/weights/comfy", { models_dir }),
  deleteWeights: (node_id: string, path: string) =>
    call<Operation>("DELETE", `/weights?${new URLSearchParams({ node_id, path })}`),
  forgetEngine: (engine: string, version: string) => call<void>("DELETE", `/engines/${engine}/${version}`),
  uninstallEngine: (engine: string, version: string, force = false) =>
    call<Operation>("DELETE", `/engines/${engine}/${version}/uninstall`, force ? { force: true } : undefined),
  alertRules: () => call<AlertRule[]>("GET", "/alerts/rules"),
  updateAlertRule: (id: string, patch: Partial<Pick<AlertRule, "threshold" | "enabled" | "severity">>) =>
    call<AlertRule>("PATCH", `/alerts/rules/${id}`, patch),
  alertEvents: (q = "") => call<AlertEvent[]>("GET", `/alerts/events?limit=100${q}`),
  ackAlert: (id: string) => call<AlertEvent>("POST", `/alerts/events/${id}/ack`),
  cluster: () => call<Cluster>("GET", "/cluster"),
  clusterHistory: (fromMs: number, stepS: number) =>
    call<Bucket[]>("GET", `/cluster/history?from=${fromMs}&step_seconds=${stepS}`),
  clusterHistorySplit: (metric: SplitMetric, fromMs: number, stepS: number) =>
    call<{ metric: string; series: SplitSeries[]; buckets: Bucket[] }>(
      "GET", `/cluster/history/split?metric=${metric}&from=${fromMs}&step_seconds=${stepS}`),
  nodeHistory: (id: string, fromMs: number, stepS: number) =>
    call<Bucket[]>("GET", `/nodes/${id}/history?from=${fromMs}&step_seconds=${stepS}`),
  modelHistory: (id: string, fromMs: number, stepS: number) =>
    call<Bucket[]>("GET", `/models/${id}/history?from=${fromMs}&step_seconds=${stepS}`),
  latency: (id: string, windowS: number) => call<Latency>("GET", `/models/${id}/latency?window_s=${windowS}`),
  hfTokens: () => call<HfToken[]>("GET", "/hf/tokens"),
  createHfToken: (name: string, token: string, hosts: string[]) => call<HfToken>("POST", "/hf/tokens", { name, token, hosts }),
  setTokenHosts: (id: string, hosts: string[]) => call<HfToken>("PATCH", `/hf/tokens/${id}`, { hosts }),
  deleteHfToken: (id: string) => call<void>("DELETE", `/hf/tokens/${id}`),
  accessKeys: () => call<AccessKey[]>("GET", "/access-keys"),
  createAccessKey: (name: string, expires_days?: number) => call<AccessKey>("POST", "/access-keys", { name, scope: "comfyui", expires_days }),
  revokeAccessKey: (id: string) => call<void>("DELETE", `/access-keys/${id}`),
  hfResolve: (q: { repo: string; revision?: string; mode?: string; file?: string; token_name?: string }) =>
    call<HfResolve>("GET", `/hf/resolve?${new URLSearchParams(Object.entries(q).filter(([, v]) => v) as [string, string][])}`),
  gatewayModels: () => call<GatewayModel[]>("GET", "/gateway/models"),
  gatewayRoutes: () => call<GatewayRoute[]>("GET", "/gateway/routes"),
  createGatewayRoute: (alias: string, targets: RouteTarget[]) => call<GatewayRoute>("POST", "/gateway/routes", { alias, targets }),
  deleteGatewayRoute: (id: string) => call<void>("DELETE", `/gateway/routes/${encodeURIComponent(id)}`),
  gatewayKeys: () => call<GatewayKey[]>("GET", "/gateway/keys"),
  createGatewayKey: (name: string, scopes: string[]) => call<GatewayKeyCreated>("POST", "/gateway/keys", { name, scopes }),
  rotateGatewayKey: (id: string) => call<GatewayKeyCreated>("POST", `/gateway/keys/${encodeURIComponent(id)}/rotate`),
  revokeGatewayKey: (id: string) => call<void>("DELETE", `/gateway/keys/${encodeURIComponent(id)}`),
  modelLogs: (id: string, tail = 500) => call<ModelLogs>("GET", `/models/${id}/logs?tail=${tail}`),
  publish: (model_id: string, name: string) => call<GatewayModel>("POST", "/gateway/models", { model_id, name }),
  unpublish: (name: string) => call<void>("DELETE", `/gateway/models/${encodeURIComponent(name)}`),
  benchHistory: (id: string) => call<BenchHistory>("GET", `/models/${id}/bench`),
  benchStart: (id: string, body: { tests: string[]; conc?: number; force?: boolean; confirm_protected?: boolean }) =>
    call<BenchRun>("POST", `/models/${id}/bench`, body),
  benchRun: (runId: string) => call<BenchRun>("GET", `/bench/runs/${encodeURIComponent(runId)}`),
  benchCancel: (runId: string) => call<void>("DELETE", `/bench/runs/${encodeURIComponent(runId)}`),
  benchLatest: () => call<BenchRun[]>("GET", "/bench/latest"),
  users: () => call<User[]>("GET", "/users"),
  createUser: (u: { username: string; password: string; role: Role; display_name?: string }) =>
    call<User>("POST", "/users", u),
  updateUser: (id: string, patch: Partial<{ role: Role; disabled: boolean; password: string; display_name: string }>) =>
    call<User>("PATCH", `/users/${id}`, patch),
  deleteUser: (id: string) => call<void>("DELETE", `/users/${id}`),
};

export const atLeast = (u: User, r: Role) =>
  (["viewer", "operator", "admin"] as const).indexOf(u.role) >= ["viewer", "operator", "admin"].indexOf(r);

export function fmtBytes(n?: number): string {
  if (!n) return "—";
  const gib = n / 2 ** 30;
  return gib >= 1 ? `${gib.toFixed(1)} GiB` : `${(n / 2 ** 20).toFixed(0)} MiB`;
}

export function fmtAgo(ms?: number): string {
  if (!ms) return tr("никогда");
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 60) return tr("{0} с назад", s);
  if (s < 3600) return tr("{0} мин назад", Math.round(s / 60));
  return new Date(ms).toLocaleString(locale());
}
