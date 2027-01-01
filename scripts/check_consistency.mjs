// check_consistency.mjs — гейт этапа 0: консистентность контрактов.
// Проверки: enums model/node/env/request/source_kind/Error.code (ADR-000 ↔ openapi ↔ DDL),
// трассировка требований spec↔TESTING (39/39), матрица портов (protocol↔install.sh↔ADR-001↔seed),
// имена полей weights (openapi↔spec), ссылки на разделы ADR-000/ADR-001 во всех документах.
// Запуск: node scripts/check_consistency.mjs            — основной прогон (exit 0/1)
//         node scripts/check_consistency.mjs --selftest — 5 инъекций дефектов (должны ловиться)
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
const yaml = require('../tools/node_modules/js-yaml');
const DD = 'docs/design/';   // проектные документы v0.3
const R = (p) => readFileSync(new URL('../' + p, import.meta.url), 'utf8');

export function loadAll() {
  return {
    adr: R(DD + 'adr/ADR-000-resheniya-etapa-0.md'),
    adr1: R(DD + 'adr/ADR-001-peresmotr-arhitektury-v0.3.md'),
    protoFile: R('proto/agent.proto'),
    // ключ — имя относительно docs/design/ (openapi.yaml — в корне)
    docs: Object.fromEntries(['dgx-spark-manager-spec.md', 'dev-plan.md', 'TESTING.md', 'protocol-mtls-grpc.md',
      'engine-isolation-arm64.md', 'integrations.md', 'observability-metrics.md', 'manifests.md',
      'adr/ADR-000-resheniya-etapa-0.md', 'adr/ADR-001-peresmotr-arhitektury-v0.3.md', 'openapi.yaml']
      .map((f) => [f, R(f === 'openapi.yaml' ? f : DD + f)])),
    api: yaml.load(R('openapi.yaml')),
    ddl: R('db/migrations/0001_registry_base.sql') + '\n' + R('db/migrations/0002_defaults.sql') + '\n' +
         R('db/migrations/0003_adr001.sql'),
    spec: R(DD + 'dgx-spark-manager-spec.md'),
    testing: R(DD + 'TESTING.md'),
    proto: R(DD + 'protocol-mtls-grpc.md'),
    install: R('scripts/install.sh'),
  };
}

const norm = (a) => [...new Set(a)].sort().join('|');
const eq = (a, b) => norm(a) === norm(b);
const diff = (a, b) => norm([...a.filter((x) => !b.includes(x)), ...b.filter((x) => !a.includes(x))]);

// ADR §2: строка вида | `name` | `a`, `b` | ... |
export function adrRow(adr, name) {
  const m = adr.match(new RegExp('`' + name + '`[^|\\n]*\\|([^|]+)\\|'));
  if (!m) throw new Error('ADR-000: строка enum не найдена: ' + name);
  return [...m[1].matchAll(/`([a-z_0-9]+)`/g)].map((x) => x[1]);
}

// DDL: блок CREATE TABLE таблицы, затем CHECK (col IN ('a','b',...)) (многострочно)
export function ddlCheck(ddl, table, col) {
  const tb = new RegExp('CREATE TABLE[^;(]*?\\b' + table + '\\b\\s*\\(([\\s\\S]*?)\\n\\);', 'm').exec(ddl);
  if (!tb) throw new Error('DDL: таблица не найдена: ' + table);
  const cc = new RegExp('\\b' + col + '\\b[\\s\\S]{0,120}?CHECK\\s*\\(\\w+\\s+IN\\s*\\(([^)]*)\\)\\)').exec(tb[1]);
  if (!cc) throw new Error('DDL: CHECK не найден: ' + table + '.' + col);
  return [...cc[1].matchAll(/'([^']+)'/g)].map((x) => x[1]);
}

const schemaEnum = (api, schema, path) => {
  const s = api?.components?.schemas?.[schema];
  const e = path.reduce((o, k) => (o ? o[k] : undefined), s)?.enum;
  if (!e) throw new Error('openapi: enum не найден: ' + schema + '.' + path.join('.'));
  return e;
};

export function checks(D) {
  const out = [];
  const rec = (name, ok, detail) => out.push({ name, ok, detail });

  // C1 model.status
  const m1 = adrRow(D.adr, 'model.status'), m2 = ddlCheck(D.ddl, 'model', 'status'),
        m3 = schemaEnum(D.api, 'Model', ['properties', 'status']);
  rec('C1 model.status', eq(m1, m2) && eq(m1, m3), diff(m1, m3) + ' / ' + diff(m1, m2));

  // C2 node.status
  const n1 = adrRow(D.adr, 'node.status'), n2 = ddlCheck(D.ddl, 'node', 'status'),
        n3 = schemaEnum(D.api, 'Node', ['properties', 'status']);
  rec('C2 node.status', eq(n1, n2) && eq(n1, n3), diff(n1, n3) + ' / ' + diff(n1, n2));

  // C3 model_request.status
  const r1 = adrRow(D.adr, 'model_request.status'), r2 = ddlCheck(D.ddl, 'model_request', 'status'),
        r3 = schemaEnum(D.api, 'ModelRequestItem', ['properties', 'status']);
  rec('C3 model_request.status', eq(r1, r2) && eq(r1, r3), diff(r1, r3) + ' / ' + diff(r1, r2));

  // C4 Error.code: каждый канон-код — в openapi Error.error.code.enum
  const e1 = adrRow(D.adr, 'Error.code'), e2 = schemaEnum(D.api, 'Error', ['properties', 'error', 'properties', 'code']);
  rec('C4 Error.code', e1.every((c) => e2.includes(c)) && e2.every((c) => e1.includes(c)), diff(e1, e2));

  // C5 environment(+node).status: оба DDL-enum ⊆ ADR-объединения и ⊆ openapi Environment
  const a5 = adrRow(D.adr, 'environment_node.status'), d5 = ddlCheck(D.ddl, 'environment_node', 'status'),
        d5e = ddlCheck(D.ddl, 'environment', 'status'), o5 = schemaEnum(D.api, 'EngineVersion', ['properties', 'status']);
  rec('C5 environment*.status', d5.every((s) => o5.includes(s)) && d5e.every((s) => o5.includes(s)) &&
      d5.every((s) => a5.includes(s)), diff(d5, o5) + ' / ' + diff(d5e, o5));

  // C6 weights.source_kind
  const w1 = ddlCheck(D.ddl, 'model_weights', 'source_kind'),
        w2 = schemaEnum(D.api, 'Weights', ['properties', 'source_kind']);
  rec('C6 source_kind', eq(w1, w2) && eq(w1, ['local', 'hf', 'url']), diff(w1, w2));

  // C9 channel: DDL == openapi EngineVersion == EnvInstallRequest
  const c9d = ddlCheck(D.ddl, 'environment', 'channel'),
        c9a = schemaEnum(D.api, 'EngineVersion', ['properties', 'channel']),
        c9b = schemaEnum(D.api, 'EnvInstallRequest', ['properties', 'channel']);
  rec('C9 channel', eq(c9d, c9a) && eq(c9d, c9b), diff(c9d, c9a) + ' / ' + diff(c9d, c9b));

  // C7 трассировка: множество ID требований (spec) == множество строк TESTING; всего 39 (ADR-001 §11)
  const ids = (s) => [...s.matchAll(/\*\*(RT-\d+a?|NF-\d+)\b/g)].map((x) => x[1]);
  const tids = [...D.testing.matchAll(/^\|\s*(RT-\d+a?|NF-\d+)\s*\|/gm)].map((x) => x[1]);
  const sids = [...new Set(ids(D.spec))].filter((x) => x !== 'RT-');
  rec('C7 traceability', eq(sids, tids) && tids.length === 39,
      'spec=' + sids.length + ' testing=' + tids.length + ' diff=' + diff(sids, tids));

  // C8 порты (ADR-001 §9): 18443/8443 в protocol+install.sh+ADR-001, шлюз 4000 в install.sh+ADR-001;
  // порт агента 19443 удалён (нет в protocol/proto/install.sh); serving-диапазон в seed
  const portsOk = (t) => ['18443', '8443'].every((p) => t.includes(p));
  const no19443 = ![D.proto, D.protoFile, D.install].some((t) => t.includes('19443'));
  rec('C8 ports', portsOk(D.proto) && portsOk(D.install) && portsOk(D.adr1) && no19443 &&
      D.install.includes('4000') && D.adr1.includes('4000') &&
      D.ddl.includes('18000') && D.ddl.includes('18999'),
      'protocol=' + portsOk(D.proto) + ' install=' + portsOk(D.install) + ' adr1=' + portsOk(D.adr1) +
      ' no19443=' + no19443);

  // C10 weights (ADR-001 §10): openapi Weights.hf = {repo,file,revision,token_name,mode}; spec §7 и ADR-000
  // используют те же имена (без hf_repo/hf_file/token_id/repo_id)
  const hfProps = Object.keys(D.api?.components?.schemas?.Weights?.properties?.hf?.properties || {});
  const hfMode = D.api?.components?.schemas?.Weights?.properties?.hf?.properties?.mode?.enum || [];
  const legacy = /\b(hf_repo|hf_file|token_id|repo_id)\b/;
  const leaks = ['dgx-spark-manager-spec.md', 'adr/ADR-000-resheniya-etapa-0.md', 'integrations.md']
    .filter((f) => legacy.test(D.docs[f]));
  rec('C10 weights names', eq(hfProps, ['repo', 'file', 'revision', 'token_name', 'mode']) &&
      eq(hfMode, ['file', 'snapshot']) && leaks.length === 0,
      'hf=' + hfProps.join(',') + ' leaks=' + leaks.join(','));

  // C11 ссылки «ADR-000 §N» / «ADR-001 §N» указывают на существующие разделы (## N.)
  const sections = (t) => new Set([...t.matchAll(/^## (\d+)\./gm)].map((m) => m[1]));
  const have = { '000': sections(D.adr), '001': sections(D.adr1) };
  const broken = [];
  for (const [f, t] of Object.entries(D.docs)) {
    for (const m of t.matchAll(/ADR-(000|001) §(\d+)/g)) {
      if (!have[m[1]].has(m[2])) broken.push(f + ':' + m[0]);
    }
    if (/ADR-[67]\b/.test(t)) broken.push(f + ':ADR-6/7');
  }
  rec('C11 ADR refs', broken.length === 0, [...new Set(broken)].join(', '));
  return out;
}

const run = (D) => checks(D);

if (process.argv.includes('--selftest')) {
  const inj = [
    ['model.status enum сломан', (D) => D.api.components.schemas.Model.properties.status.enum.pop()],
    ['строка RT удалена из TESTING', (D) => { D.testing = D.testing.replace(/^\| RT-15 .*\n/m, ''); }],
    ['порт 18443 потерян в install.sh', (D) => { D.install = D.install.replaceAll('18443', 'XXXXX'); }],
    ['legacy-имя weights в spec', (D) => { D.docs['dgx-spark-manager-spec.md'] += '\nhf_repo'; }],
    ['ссылка на несуществующий раздел ADR', (D) => { D.docs['dev-plan.md'] += '\nсм. ADR-001 §42'; }],
  ];
  let allCaught = true;
  for (const [name, mutate] of inj) {
    const D = loadAll();
    mutate(D);
    const fails = run(D).filter((c) => !c.ok);
    console.log((fails.length ? 'CAUGHT' : 'MISSED') + '  [' + name + '] -> ' + fails.map((f) => f.name).join(','));
    if (!fails.length) allCaught = false;
  }
  process.exit(allCaught ? 0 : 1);
}

const results = run(loadAll());
for (const c of results) console.log((c.ok ? 'OK  ' : 'FAIL') + '  ' + c.name + (c.ok ? '' : '  <' + c.detail + '>'));
const bad = results.filter((c) => !c.ok);
console.log(bad.length ? 'ИТОГО: FAIL (' + bad.length + ')' : 'ИТОГО: PASS ' + results.length + '/' + results.length);
process.exit(bad.length ? 1 : 0);
