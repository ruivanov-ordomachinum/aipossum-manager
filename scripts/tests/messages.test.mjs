// Перевод сообщений менеджера по шаблонам (ui/src/messages.ts): node --test scripts/tests/messages.test.mjs
import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import test from "node:test";
import { localize, translator } from "../../ui/src/messages.ts";

const dir = new URL("../../ui/src/locales/", import.meta.url);
const t = translator({
  "модель не найдена": "model not found", "агент не ответил за {0} с": "no answer from the agent in {0} s",
  "{0}; возврат: {1}": "{0}; going back: {1}", "нет файла {0}": "file {0} is missing",
  "{0} на узле {1}": "on node {1}: {0}", "перезапуск": "restart", "веса": "weights", "драфт: {0}": "draft: {0}",
  "скачивание весов {0} / {1}": "downloading weights {0} / {1}", "узел перегрет": "node too hot",
});

test("готовая строка узнаётся вместе с подставленными значениями", () => {
  assert.equal(t("модель не найдена"), "model not found");
  assert.equal(t("агент не ответил за 60 с"), "no answer from the agent in 60 s");
  assert.equal(t("перезапуск на узле spark-1"), "on node spark-1: restart");           // другой порядок и вложенность
  assert.equal(t("нет файла /a/b; возврат: модель не найдена"), "file /a/b is missing; going back: model not found");
});

test("составное сообщение переводится по частям", () => {
  assert.equal(t("драфт: скачивание весов 1.0 GiB / 2.0 GiB"), "draft: downloading weights 1.0 GiB / 2.0 GiB");
  assert.equal(t("HTTP 500 — узел перегрет, подождите"), "HTTP 500 — node too hot, подождите");
});

test("чужой текст не трогается", () => {
  for (const s of ["out of memory", "весами", "моя модель", ""]) assert.equal(t(s), s);
});

test("в ответе API переводятся только поля с текстом менеджера", () => {
  const a = { name: "веса", error: "модель не найдена", progress: { pct: 1, message: "драфт: x" }, list: [{ reason: "перезапуск", text: "веса" }] };
  assert.deepEqual(localize(a, t), { name: "веса", error: "model not found",
    progress: { pct: 1, message: "draft: x", raw: "драфт: x" }, list: [{ reason: "restart", text: "веса" }] });
  assert.deepEqual(localize({ problems: ["модель не найдена"], n: 1 }, t, true), { problems: ["model not found"], n: 1 });
});

for (const f of readdirSync(dir)) {
  test(`${f}: каждое сообщение узнаётся и не остаётся русским`, () => {
    const { msg } = JSON.parse(readFileSync(new URL(f, dir), "utf8"));
    const tr = translator(msg);
    for (const ru of Object.keys(msg)) {
      const got = tr(ru.replace(/\{(\d+)\}/g, (_, i) => `<${i}>`));
      assert.ok(!/[А-Яа-яЁё]/.test(got), `${ru} → ${got}`);
      for (const m of ru.matchAll(/\{(\d+)\}/g)) assert.ok(got.includes(`<${m[1]}>`), `${ru} → ${got}: потеряно значение ${m[1]}`);
    }
  });
}
