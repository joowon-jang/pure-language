// Adapter tests with fake hosts: node --test tests/js/
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { homedir, tmpdir } from "node:os";
import { join } from "node:path";
import piExt, { _setAiForTests, _agentDirs } from "../../js/pi-extension.mjs";
import openclaw from "../../js/openclaw.mjs";
import opencode from "../../js/opencode.mjs";
import dsh from "../../js/dsh.mjs";
import * as E from "../../js/engine.mjs";
import { _resetPause, Turns, cleanAnswer, displayText, toolReminder, makeRewriter } from "../../js/common.mjs";
import { loadSettings } from "../../js/settings.mjs";

beforeEach(() => _resetPause());

process.env.PURE_LANGUAGE_CONFIG = "";

function fakePi() {
  const h = {};
  return { h, on: (name, fn) => ((h[name] ??= []).push(fn)), registerAssistantTextRenderer: (fn) => (h.renderer = fn) };
}
const ctx = (id = "s1") => ({
  sessionManager: { getSessionId: () => id },
  model: { provider: "fake", id: "m" },
  modelRegistry: { getApiKey: async () => "k" },
});
const fakeAi = (fn) => ({
  completeSimple: async (model, context) => ({ role: "assistant", stopReason: "stop", content: [{ type: "text", text: fn(context) }] }),
});
const linesOf = (context) => context.messages[0].content.split("\n").map((l) => l.replace(/^\d+\t/, ""));

test("engine: detect, guard and local fix", async () => {
  assert.equal(E.detectLanguage("일본 IT 기업의 내정 프로세스에 대해 알려줘"), "ko");
  const r = E.cleanLocal("보통 中小企業 기준입니다.", { target: "ko" });
  assert.equal(r.text, "보통 중소기업 기준입니다.");
});

test("pi family: guard as hidden message, then rewrite through the host model", async () => {
  _setAiForTests(fakeAi((c) => JSON.stringify({ lines: linesOf(c).map(() => "보통 일주일 정도 걸리고 까다로운 편입니다.") })));
  const pi = fakePi();
  piExt(pi);
  const c = ctx();
  const start = await pi.h.before_agent_start[0]({ type: "before_agent_start", reason: "prompt", prompt: "일본 IT 기업 채용 절차 알려줘", systemPrompt: [] }, c);
  assert.equal(start.message.customType, "pure-language");
  assert.equal(start.message.display, false);
  assert.match(start.message.content, /한국어/);
  const msg = { role: "assistant", content: [{ type: "text", text: "보통 one week 정도 걸리고 tricky한 편입니다." }, { type: "toolCall", id: "t" }] };
  const out = await pi.h.assistant_message[0]({ type: "assistant_message", message: msg }, c);
  assert.equal(out.content.length, 2);
  assert.equal(out.content[0].text, "보통 일주일 정도 걸리고 까다로운 편입니다.");
  assert.deepEqual(out.content[1], { type: "toolCall", id: "t" });
  // Oh My Pi handled it: message_end must not run a second pass
  assert.equal(await pi.h.message_end[0]({ type: "message_end", message: msg }, c), undefined);
  const stop = await pi.h.session_stop[0]({ type: "session_stop", stop_hook_active: false }, c);
  assert.equal(stop, undefined);
});

test("pi family: a word the tables could fix still goes to the model", async () => {
  const seen = [];
  _setAiForTests(fakeAi((c) => { seen.push(...linesOf(c)); return JSON.stringify({ lines: ["보통 서류 전형을 거칩니다."] }); }));
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s5");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "일본 채용 절차 알려줘", systemPrompt: [] }, c);
  const out = await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "보통 書類選考를 거칩니다." }] } }, c);
  assert.deepEqual(seen, ["보통 書類選考를 거칩니다."]);
  assert.equal(out.content[0].text, "보통 서류 전형을 거칩니다.");
});

test("oh my pi: streaming display hides leaked words", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s6");
  assert.equal(pi.h.renderer({ text: "오늘 meeting에서", streaming: true }), undefined); // no turn yet
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "회의 결과 알려줘", systemPrompt: [] }, c);
  assert.equal(pi.h.renderer({ text: "오늘 schedule을 정하고 tricky한 부분", streaming: true }), "오늘 일정을 정하고 …한 부분");
  assert.equal(pi.h.renderer({ text: "오늘 schedule을 정하고 tricky한 부분", streaming: false }), undefined);
  assert.equal(pi.h.renderer({ text: "오늘 일정을 정했습니다.", streaming: false }), undefined);
  // Turn change must not reuse the previous turn's memo for identical text
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "answer in English please", systemPrompt: [] }, c);
  assert.equal(pi.h.renderer({ text: "오늘 schedule을 정하고 tricky한 부분", streaming: true }), "… schedule… … tricky… …");
});

test("pi: message_end returns a replacement message", async () => {
  _setAiForTests(fakeAi((c) => JSON.stringify({ lines: linesOf(c).map(() => "결과를 확인했습니다.") })));
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s2");
  await pi.h.before_agent_start[0]({ type: "before_agent_start", messageType: "user", prompt: "결과 확인해줘", systemPrompt: "" }, c);
  const msg = { role: "assistant", content: [{ type: "text", text: "결과를 check했습니다 legally." }] };
  const out = await pi.h.message_end[0]({ type: "message_end", message: msg }, c);
  assert.equal(out.message.role, "assistant");
  assert.equal(out.message.content[0].text, "결과를 확인했습니다.");
});

test("pi family: no model available -> local fixes, no correction turn for leftover words", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s3");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "일본 취업 절차를 알려줘", systemPrompt: [] }, c);
  const text = "日本の中途採用에서는 承諾書를 요구합니다. 취소理由是 legally 검토 needed 합니다.";
  const out = await pi.h.message_end[0]({ message: { role: "assistant", content: [{ type: "text", text }] } }, c);
  assert.ok(!out || !out.message.content[0].text.includes("⚠"));
  // the message was already fixed in place: a correction turn would only repeat it
  assert.equal(await pi.h.agent_before_settle[0]({ entries: [] }, c), undefined);
});

test("pi family: a reply left in another language altogether is asked for once", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s3w");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "일본 취업 절차를 알려줘", systemPrompt: [] }, c);
  const text = "Most companies in Japan hire new graduates in April. The process usually takes " +
    "several months and includes document screening, aptitude tests and two or three interviews.";
  await pi.h.message_end[0]({ message: { role: "assistant", content: [{ type: "text", text }] } }, c);
  const r = await pi.h.agent_before_settle[0]({ entries: [] }, c);
  assert.equal(r.continue, true);
  assert.equal(r.entries[0].customType, "pure-language");
  assert.match(r.entries[0].content, /written in English/);
  // only once per turn
  assert.equal(await pi.h.agent_before_settle[0]({ entries: [] }, c), undefined);
});

test("pi family: tool output quoted verbatim stays", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s4");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "명령 실행해서 결과 보여줘", systemPrompt: [] }, c);
  await pi.h.tool_result[0]({
    content: [{
      type: "text",
      text: "Access is denied because the service is still running.\ncf75bfb 2026-11-28 feat(runtimes,downloads): pause engine downloads and add clear-all",
    }],
  }, c);
  for (const text of [
    "결과는 \"Access is denied because the service is still running.\"입니다.",
    "- `모두 지우기`는 커밋 `cf75bfb`(2026-11-28, \"feat(runtimes,downloads): pause engine downloads and add clear-all\")로 들어왔고, 현재 HEAD(`main`)에 포함돼 있습니다.",
  ]) {
    const out = await pi.h.message_end[0]({ message: { role: "assistant", content: [{ type: "text", text }] } }, c);
    assert.equal(out, undefined);
  }
});

test("pi family: reasoning model rewrite disables reasoning and raises token budget", async () => {
  const seenOpts = [];
  _setAiForTests({
    completeSimple: async (model, context, opts) => {
      seenOpts.push(opts);
      return {
        role: "assistant",
        stopReason: "stop",
        content: [{ type: "text", text: JSON.stringify({ lines: linesOf(context).map(() => "보통 일주일 정도 걸립니다.") }) }],
      };
    },
  });
  const pi = fakePi();
  piExt(pi);
  const c = {
    ...ctx("s-reason"),
    model: { provider: "aiolm", id: "Qwen3.8-Flash", reasoning: true, maxTokens: 32768 },
  };
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "배포 절차 알려줘", systemPrompt: [] }, c);
  const out = await pi.h.assistant_message[0]({
    message: { role: "assistant", content: [{ type: "text", text: "보통 one week 정도 걸립니다." }] },
  }, c);
  assert.equal(out.content[0].text, "보통 일주일 정도 걸립니다.");
  assert.equal(seenOpts.length, 1);
  assert.equal(seenOpts[0].disableReasoning, true);
  assert.ok(seenOpts[0].maxTokens >= 1024);
});

test("pi family: rewrite failures stay silent without debug env", async () => {
  const origWarn = console.warn;
  const origDebug = process.env.PURE_LANGUAGE_DEBUG;
  delete process.env.PURE_LANGUAGE_DEBUG;
  const warns = [];
  console.warn = (...a) => warns.push(a);
  try {
    _setAiForTests({ completeSimple: async () => { throw new Error("boom"); } });
    const pi = fakePi();
    piExt(pi);
    const c = ctx("s-silent");
    await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "결과 알려줘", systemPrompt: [] }, c);
    const out = await pi.h.assistant_message[0]({
      message: { role: "assistant", content: [{ type: "text", text: "오늘 schedule이 tricky합니다." }] },
    }, c);
    assert.equal(out.content[0].text, "오늘 일정이 tricky합니다.");
    assert.equal(warns.length, 0);
  } finally {
    console.warn = origWarn;
    if (origDebug !== undefined) process.env.PURE_LANGUAGE_DEBUG = origDebug;
  }
});

test("pi family: single bad JSON reply does not pause; two consecutive ones pause", async () => {
  let calls = 0;
  let mode = "bad";
  _setAiForTests({
    completeSimple: async () => {
      calls++;
      const text = mode === "good" ? JSON.stringify({ lines: ["이건 까다로운 부분입니다."] }) : "not valid json";
      return { role: "assistant", stopReason: "stop", content: [{ type: "text", text }] };
    },
  });
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s-badjson");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "설정 알려줘", systemPrompt: [] }, c);

  // 1st bad JSON: does not pause
  await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "이건 tricky한 1번입니다." }] } }, c);
  assert.equal(calls, 1);

  // Next call still runs and resets counter on valid JSON
  mode = "good";
  const ok = await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "이건 tricky한 2번입니다." }] } }, c);
  assert.equal(calls, 2);
  assert.equal(ok.content[0].text, "이건 까다로운 부분입니다.");

  // Two consecutive bad JSONs trigger the pause
  mode = "bad";
  await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "이건 tricky한 3번입니다." }] } }, c);
  assert.equal(calls, 3);
  await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "이건 tricky한 4번입니다." }] } }, c);
  assert.equal(calls, 4);

  // Subsequent rewrite skips the model while paused
  await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "이건 tricky한 5번입니다." }] } }, c);
  assert.equal(calls, 4);
});

function fakeOpenClaw(complete) {
  const h = {};
  const api = { pluginConfig: {}, runtime: { llm: { complete } }, on: (n, fn) => ((h[n] ??= []).push(fn)) };
  openclaw.register(api);
  return h;
}

test("openclaw: guard, outgoing rewrite and revise for a wrong-language reply", async () => {
  const h = fakeOpenClaw(async ({ messages }) => ({
    stopReason: "stop",
    text: JSON.stringify({ lines: messages[0].content.split("\n").map(() => "보통 일주일 정도 걸립니다.") }),
  }));
  const c = { sessionKey: "agent:main:main" };
  const g = h.before_prompt_build[0]({ prompt: "x", currentUserMessage: "일본 IT 기업 채용 기간 알려줘", messages: [] }, c);
  assert.match(g.appendContext, /한국어/);
  const sent = await h.message_sending[0]({ to: "u", content: "보통 one week 정도 걸립니다." }, c);
  assert.equal(sent.content, "보통 일주일 정도 걸립니다.");
  const english = "The hiring process in Japan usually takes about one week from the final interview to the offer letter, and the company then asks for a signed acceptance.";
  const fin = await h.before_agent_finalize[0]({ sessionId: "x", sessionKey: "agent:main:main", stopHookActive: false, lastAssistantMessage: english }, c);
  assert.equal(fin.action, "revise");
  assert.match(fin.retry.instruction, /written in English/);
  assert.equal(await h.before_agent_finalize[0]({ sessionKey: "agent:main:main", stopHookActive: false, lastAssistantMessage: english }, c), undefined);
  // the extra pass keeps the turn language even though our instruction is English
  const again = h.before_prompt_build[0]({ prompt: fin.retry.instruction, currentUserMessage: "", messages: [] }, c);
  assert.match(again.appendContext, /한국어/);
});

test("openclaw: one stray word -> whole reply rewritten by the model; rules only on the extra pass", async () => {
  const h = fakeOpenClaw(async () => { throw new Error("no auth"); });
  const c = { sessionKey: "k3" };
  h.before_prompt_build[0]({ prompt: "일본 채용 절차 알려줘", messages: [] }, c);
  const draft = "오늘 meeting에서 schedule을 정했습니다.";
  const msg = { role: "assistant", content: [{ type: "text", text: draft }] };
  // first draft: stored as is, because the model rewrites it next
  assert.equal(h.before_message_write[0]({ message: msg, sessionKey: "k3" }, c), undefined);
  const fin = await h.before_agent_finalize[0]({ sessionKey: "k3", stopHookActive: false, lastAssistantMessage: draft }, c);
  assert.equal(fin.action, "revise");
  assert.match(fin.retry.instruction, /Write the complete reply again/);
  // the extra pass still leaks: rule fixes are the last resort, no second revise
  h.before_prompt_build[0]({ prompt: fin.retry.instruction, currentUserMessage: "", messages: [] }, c);
  const out = h.before_message_write[0]({ message: msg, sessionKey: "k3" }, c);
  assert.equal(out.message.content[0].text, "오늘 meeting에서 일정을 정했습니다.");
  assert.equal(await h.before_agent_finalize[0]({ sessionKey: "k3", stopHookActive: false, lastAssistantMessage: draft }, c), undefined);
});

test("openclaw: rewrite failure leaves no warning marks", async () => {
  const h = fakeOpenClaw(async () => { throw new Error("no auth"); });
  const c = { sessionKey: "k2" };
  h.before_prompt_build[0]({ prompt: "일본 채용 절차 알려줘", messages: [] }, c);
  const sent = await h.message_sending[0]({ to: "u", content: "보통 中小企業은 one week 걸립니다." }, c);
  assert.equal(sent.content, "보통 중소기업은 one week 걸립니다.");
});

test("host-notice patterns stay linear", () => {
  const line = "[A" + "-A".repeat(99);
  for (const text of [line, line + "] x", line + "]", "안녕\n" + line]) {
    const start = performance.now();
    E.stripHostNotes(text);
    assert.ok(performance.now() - start < 100, text.slice(0, 30));
  }
  let start = performance.now();
  E.stripHostNotes(Array(2000).fill("[Note 메모").join("\n") + "\n끝");
  assert.ok(performance.now() - start < 500);
  start = performance.now();
  E.stripHostNotes("[Note " + "a".repeat(100000));
  assert.ok(performance.now() - start < 100);
  const msg = "한국어로 답해 줘\n\n[System: The skills available changed.\nNow available:\n    - korean-only-output: Use for all replies]";
  assert.equal(E.stripHostNotes(msg), "한국어로 답해 줘");
  assert.equal(E.stripHostNotes("[OUT-OF-BAND USER MESSAGE — a direct message]\n확실하게 수정해.\n[/OUT-OF-BAND USER MESSAGE]"), "확실하게 수정해.");
  // Hermes appends an English note for every @file: attachment; it must not set the language
  const att = "@file:Downloads/【KOREC専用】履歴書_JANG_JOOWON.xlsx\n\n여기에 병역을 추가해줘.\n2018년9월입대 2020년4월전역\n대한민국 육군\n\n--- Attached Context ---\n\n📎 @file:Downloads/【KOREC専用】履歴書_JANG_JOOWON.xlsx (application/vnd.ms-excel, 557.8 KB) — binary file, not inlined as text. It is available on disk at `C:\\\\Users\\\\x\\\\a.xlsx`. Use your tools to work with it (read or convert it, extract its text, or view/render it as needed); do not tell the user the file type is unsupported.";
  assert.equal(E.stripHostNotes(att).split("\n").at(-1), "대한민국 육군");
  assert.equal(E.stripHostNotes("고쳐 줘\n\n--- Context Warnings ---\n- @x: not expanded"), "고쳐 줘");
  start = performance.now();
  E.stripHostNotes("\n".repeat(20000) + "--- Attached Context ---");
  assert.ok(performance.now() - start < 100);
});

test("paths, URLs and MEDIA: lines stay intact", () => {
  const text = "수정본입니다.\n\nMEDIA:C:\\Users\\me\\Downloads\\【KOREC専用】履歴書_JANG_JOOWON_v2.xlsx\n" +
    "- 원본 C:\\Users\\x\\【KOREC専用】履歴書.xlsx 와 ~/.hermes/専用/a.txt 는 그대로입니다.";
  const r = E.cleanLocal(text, { target: "ko", allowed: ["ko"] }, true);
  assert.equal(r.text, text);
  assert.deepEqual(r.hits, []);
  const spans = (l) => E.pathSpans(l).map(([a, b]) => l.slice(a, b));
  assert.deepEqual(spans("(C:\\Users\\x\\a.txt) 확인"), ["C:\\Users\\x\\a.txt"]);
  assert.deepEqual(spans("주소는 https://example.com/a(b) 입니다."), ["https://example.com/a(b)"]);
  assert.deepEqual(spans("예/아니오, and/or, 1/2/3"), []);
  for (const line of ["/" + "a".repeat(20000), "/a".repeat(10000) + " x", "C:\\" + "a\\".repeat(10000),
    "~/" + "a/".repeat(10000), "MEDIA:" + "x".repeat(20000)]) {
    const start = performance.now();
    E.pathSpans(line);
    assert.ok(performance.now() - start < 100, line.slice(0, 20));
  }
});

test("displayText preserves inline code and unrelated substrings", () => {
  const turn = { target: "ko", allowed: new Set(["ko"]), skip: false, text: "설명해줘", userWords: new Set(), userCjk: new Set(), tools: [] };
  assert.equal(
    displayText("`index.ts`의 `initialize()` 안에서 in 사용됩니다.", turn, { max_lines: 20 }),
    "`index.ts`의 `initialize()` 안에서 … 사용됩니다.",
  );
});

test("pi family: interim toolCall leak does not trigger session_stop after clean final reply", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s-multistep");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "파일 확인해줘", systemPrompt: [] }, c);
  await pi.h.assistant_message[0]({
    message: {
      role: "assistant",
      content: [
        { type: "text", text: "Let me check the files in this repository first to understand how the settings work." },
        { type: "toolCall", id: "t1", name: "bash" },
      ],
    },
  }, c);
  await pi.h.assistant_message[0]({
    message: {
      role: "assistant",
      content: [{ type: "text", text: "확인했습니다. 문제는 없습니다." }],
    },
  }, c);
  assert.equal(await pi.h.session_stop[0]({ stop_hook_active: false }, c), undefined);
  assert.equal(await pi.h.agent_before_settle[0]({ entries: [] }, c), undefined);
});

test("cleanAnswer preserves genuine warning emoji and respects mark setting", async () => {
  const turn = { target: "ko", allowed: new Set(["ko"]), skip: false, text: "설명해줘", userWords: new Set(), userCjk: new Set(), tools: [] };
  const baseCfg = { rewrite: true, local_fix: "fallback", max_lines: 20, mark: false };
  const kept = await cleanAnswer("⚠ 주의: 이 설정은 tricky합니다.", turn, baseCfg, async () => ["⚠ 주의: 이 설정은 까다롭습니다."]);
  assert.equal(kept.text, "⚠ 주의: 이 설정은 까다롭습니다.");
  const marked = await cleanAnswer("오늘 tricky한 부분입니다.", turn, { ...baseCfg, mark: true }, null);
  assert.equal(marked.text, "오늘 tricky⚠한 부분입니다.");
});

test("loadSettings preserves mark boolean and _agentDirs respects host priority", () => {
  assert.equal(loadSettings([], { mark: true }).mark, true);
  assert.equal(loadSettings([], {}).mark, false);
  const prev = process.env.PI_CODING_AGENT_DIR;
  try {
    delete process.env.PI_CODING_AGENT_DIR;
    const h = homedir();
    assert.deepEqual(_agentDirs(true), [join(h, ".pi", "agent"), join(h, ".omp", "agent")]);
    assert.deepEqual(_agentDirs(false), [join(h, ".omp", "agent"), join(h, ".pi", "agent")]);
    process.env.PI_CODING_AGENT_DIR = "/custom/pi";
    assert.equal(_agentDirs(true).at(-1), "/custom/pi");
  } finally {
    if (prev !== undefined) process.env.PI_CODING_AGENT_DIR = prev;
    else delete process.env.PI_CODING_AGENT_DIR;
  }
});

test("Turns keeps session userWords and ignores host notices", () => {
  const turns = new Turns();
  turns.start("s1", "gufo가 왜 느리지?\n\n[System: Available skills changed in conversation]", { default_language: "ko" });
  const t1 = turns.get("s1");
  assert.ok(t1.userWords.has("gufo"));
  assert.ok(!t1.userWords.has("available"));
  turns.start("s1", "꺼줘.", { default_language: "ko" });
  assert.ok(turns.get("s1").userWords.has("gufo"));
});

test("omp: background subagent does not overwrite main TUI renderer turn", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const mainCtx = { ...ctx("main-ui"), hasUI: true };
  const subCtx = { ...ctx("sub-bg"), hasUI: false };
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "회의 일정 알려줘", systemPrompt: [] }, mainCtx);
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "Summarize the project files in English.", systemPrompt: [] }, subCtx);
  assert.equal(pi.h.renderer({ text: "오늘 schedule을 정하고 tricky한 부분", streaming: true }), "오늘 일정을 정하고 …한 부분");
});

test("pi family: authFor falls back to getApiKey when getProviderAuth is empty", async () => {
  let seenAuth;
  _setAiForTests({
    completeSimple: async (model, context, opts) => {
      seenAuth = opts.apiKey;
      return { role: "assistant", stopReason: "stop", content: [{ type: "text", text: JSON.stringify({ lines: ["보통 일주일 걸립니다."] }) }] };
    },
  });
  const pi = fakePi();
  piExt(pi);
  const c = {
    sessionManager: { getSessionId: () => "s-auth" },
    model: { provider: "fake", id: "m" },
    modelRegistry: { getProviderAuth: async () => ({}), getApiKey: async () => "fallback-key" },
  };
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "절차 알려줘", systemPrompt: [] }, c);
  const out = await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "보통 one week 걸립니다." }] } }, c);
  assert.equal(out.content[0].text, "보통 일주일 걸립니다.");
  assert.equal(seenAuth, "fallback-key");
});

test("openclaw: session isolation in cleanOutgoing and stop_action off cleans transcript", async () => {
  const h = fakeOpenClaw(async () => { throw new Error("no auth"); });
  h.before_prompt_build[0]({ prompt: "한국어로 설명해줘", messages: [] }, { sessionKey: "ko-sess" });
  h.before_prompt_build[0]({ prompt: "Please explain in English.", messages: [] }, { sessionKey: "en-sess" });
  // unknown sessionKey must NOT borrow en-sess or ko-sess
  const unknown = await h.message_sending[0]({ to: "u", content: "이건 한글 답변입니다." }, { sessionKey: "other-sess" });
  assert.equal(unknown, undefined);

  const hOffApi = {};
  openclaw.register({
    pluginConfig: { stop_action: "off" },
    runtime: { llm: { complete: async () => { throw new Error("no auth"); } } },
    on: (n, fn) => ((hOffApi[n] ??= []).push(fn)),
  });
  hOffApi.before_prompt_build[0]({ prompt: "회의 일정 알려줘", messages: [] }, { sessionKey: "off-sess" });
  const msg = { role: "assistant", content: [{ type: "text", text: "오늘 schedule을 정했습니다." }] };
  const written = hOffApi.before_message_write[0]({ message: msg, sessionKey: "off-sess" }, { sessionKey: "off-sess" });
  assert.equal(written.message.content[0].text, "오늘 일정을 정했습니다.");
});

test("cleanAnswer and displayText preserve fixGloss and guard unclosed streaming backticks", async () => {
  const turn = { target: "ko", allowed: new Set(["ko"]), skip: false, text: "설명해줘", userWords: new Set(), userCjk: new Set(), tools: [] };
  let modelCalls = 0;
  const r = await cleanAnswer("이것은 内定(내정)입니다.", turn, { rewrite: true, local_fix: "fallback", max_lines: 20, mark: false }, async (ls) => {
    modelCalls++;
    return ls;
  });
  assert.equal(r.text, "이것은 내정입니다.");
  assert.equal(modelCalls, 0);
  assert.equal(displayText("이것은 内定(내정)입니다.", turn, { max_lines: 20 }), "이것은 내정입니다.");
  assert.equal(displayText("여기 `check", turn, { max_lines: 20 }), "여기 `check");
  assert.equal(displayText("오늘 schedule과 `check", turn, { max_lines: 20 }), "오늘 일정과 `check");
  assert.equal(displayText("``done`` 다음에 `check", turn, { max_lines: 20 }), "``done`` 다음에 `check");
});

test("pi-extension falls back from @smol invalid JSON to session model, sets temperature, and handles auth errors", async () => {
  const seen = [];
  _setAiForTests({
    completeSimple: async (model, _context, opts) => {
      seen.push({ id: model.id, temp: opts.temperature, apiKey: opts.apiKey });
      if (model.id === "smol-m") return { role: "assistant", stopReason: "stop", content: [{ type: "text", text: "not json at all" }] };
      return { role: "assistant", stopReason: "stop", content: [{ type: "text", text: JSON.stringify({ lines: ["보통 이주 정도 걸립니다."] }) }] };
    },
  });
  const pi = fakePi();
  piExt(pi);
  const c = {
    sessionManager: { getSessionId: () => "s-smol" },
    model: { provider: "fake", id: "main-m", reasoning: true },
    models: { resolve: (role) => (role === "@smol" ? { provider: "fake", id: "smol-m", reasoning: false } : null) },
    modelRegistry: {
      getProviderAuth: async () => { throw new Error("auth boom"); },
      getApiKey: async () => "k-fallback",
    },
  };
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "절차 알려줘", systemPrompt: [] }, c);
  const out = await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text: "보통 two weeks 넘게 걸립니다." }] } }, c);
  assert.equal(out.content[0].text, "보통 이주 정도 걸립니다.");
  assert.deepEqual(seen, [
    { id: "smol-m", temp: 0, apiKey: "k-fallback" },
    { id: "main-m", temp: undefined, apiKey: "k-fallback" },
  ]);
});

test("openclaw user mention of [pure-language] starts new turn and isolated timeout is capped", async () => {
  const seenTimeouts = [];
  const hApi = {};
  openclaw.register({
    pluginConfig: { timeout: 25, local_fix: "first" },
    runtime: {
      llm: {
        complete: async (req) => {
          if (req.execution) {
            seenTimeouts.push(req.execution.timeoutMs);
            return { stopReason: "stop", text: JSON.stringify({ lines: ["이건 까다로운 동작입니다."] }) };
          }
          throw new Error("no direct key");
        },
      },
    },
    on: (n, fn) => ((hApi[n] ??= []).push(fn)),
  });
  const c = { sessionKey: "oc-switch" };
  hApi.before_prompt_build[0]({ prompt: "회의 일정 알려줘", messages: [] }, c);
  // New user turn mentioning [pure-language] in English must NOT reuse the prior Korean turn
  const g2 = hApi.before_prompt_build[0]({ prompt: "Did [pure-language] plugin cause this behavior?", currentUserMessage: "Did [pure-language] plugin cause this behavior?", messages: [] }, c);
  assert.match(g2.appendContext, /English/);
  // Reset back to Korean and trigger isolated timeout check
  hApi.before_prompt_build[0]({ prompt: "회의 일정 다시 알려줘", messages: [] }, c);
  const sent2 = await hApi.message_sending[0]({ to: "u", content: "이건 tricky한 동작입니다." }, c);
  assert.equal(sent2.content, "이건 까다로운 동작입니다.");
  assert.equal(seenTimeouts[0], 11500);
});

test("loadSettings validates numeric, boolean, and stop_action fields independently", () => {
  const cfg = loadSettings([], {
    timeout: true, max_lines: 14, stop_min_hits: "", rewrite: "false",
    tool_reminder: "no", stream_buffer: 0, stop_action: "bad", mark: "yes",
  });
  assert.equal(cfg.timeout, 15);
  assert.equal(cfg.max_lines, 14);
  assert.equal(cfg.stop_min_hits, 1);
  assert.equal(cfg.rewrite, true);
  assert.equal(cfg.tool_reminder, true);
  assert.equal(cfg.stream_buffer, true);
  assert.equal(cfg.stop_action, "rewrite");
  assert.equal(cfg.mark, false);
  const off = loadSettings([], { tool_reminder: false, stream_buffer: false });
  assert.equal(off.tool_reminder, false);
  assert.equal(off.stream_buffer, false);
  assert.equal(loadSettings([], { default_language: " KO " }).default_language, "ko");
  assert.equal(loadSettings([], { default_language: "   " }).default_language, "en");
});

test("openclaw.plugin.json default_language enum and description cover all engine languages", () => {
  const manifest = JSON.parse(readFileSync(new URL("../../openclaw.plugin.json", import.meta.url), "utf8"));
  const tables = JSON.parse(readFileSync(new URL("../../engine/data/tables.json", import.meta.url), "utf8"));
  const expectedCodes = Object.keys(tables.LANGS).sort();
  assert.equal(expectedCodes.length, 54);
  const dl = manifest.configSchema.properties.default_language;
  assert.equal(dl.default, "en");
  assert.deepEqual(dl.enum, expectedCodes);
  assert.ok(dl.enum.includes("no"));
  for (const [code, info] of Object.entries(tables.LANGS)) {
    assert.ok(dl.description.includes(`${code} (${info[0]})`), `missing ${code} (${info[0]})`);
  }
  assert.equal(manifest.uiHints?.default_language?.label, "Default language");
});

test("toolReminder mirrors Hermes English optimization and respects tool_reminder flag", () => {
  const koTurn = { target: "ko", skip: false, text: "이유 알려줘" };
  const enTurn = { target: "en", skip: false, text: "explain why" };
  assert.match(toolReminder(koTurn, "Access is denied", { tool_reminder: true }), /한국어/);
  assert.equal(toolReminder(koTurn, "Access is denied", { tool_reminder: false }), "");
  assert.equal(toolReminder(enTurn, "plain ASCII output 123", { tool_reminder: true }), "");
  assert.match(toolReminder(enTurn, "오류가 발생했습니다", { tool_reminder: true }), /English/);
});

async function fakeOpenCode(options = {}, msgsBySession = {}) {
  const sessionHooks = {};
  const toolHooks = {};
  const disposed = [];
  const synthetics = [];
  const ctx = {
    options,
    session: {
      hook: async (name, fn) => {
        (sessionHooks[name] ??= []).push(fn);
        return { dispose: async () => disposed.push(`session:${name}`) };
      },
      context: async ({ sessionID }) => msgsBySession[sessionID] ?? [],
      synthetic: async (input) => {
        synthetics.push(input);
        return { id: "syn-1" };
      },
    },
    tool: {
      hook: async (name, fn) => {
        (toolHooks[name] ??= []).push(fn);
        return { dispose: async () => disposed.push(`tool:${name}`) };
      },
    },
  };
  const cleanup = await opencode.setup(ctx);
  return { sessionHooks, toolHooks, disposed, synthetics, cleanup, msgsBySession };
}

test("opencode v2: prompt, deduped system guard, tool quotes + reminders, and cleanup", async () => {
  const oc = await fakeOpenCode();
  await oc.sessionHooks.prompt[0]({ sessionID: "oc1", prompt: { text: "명령 결과 확인해줘" } });
  const sys = [];
  await oc.sessionHooks.context[0]({ sessionID: "oc1", system: sys, messages: [] });
  assert.equal(sys.length, 1);
  assert.equal(sys[0].type, "text");
  assert.match(sys[0].text, /한국어/);
  // Calling context twice in the same turn must not duplicate the guard part
  await oc.sessionHooks.context[0]({ sessionID: "oc1", system: sys, messages: [] });
  assert.equal(sys.length, 1);

  // tool.execute.after: string content, array content, plain-string output, structured object output
  const resStr = {
    tool: "bash", sessionID: "oc1", status: "completed",
    result: { content: "Access is denied because the service is running." },
  };
  await oc.toolHooks["execute.after"][0](resStr);
  assert.match(resStr.result.content, /한국어/);

  const resArr = {
    tool: "bash", sessionID: "oc1", status: "completed",
    result: { content: [{ type: "text", text: "build succeeded cleanly" }] },
  };
  await oc.toolHooks["execute.after"][0](resArr);
  assert.equal(resArr.result.content.length, 2);
  assert.match(resArr.result.content[1].text, /한국어/);

  const resOut = {
    tool: "bash", sessionID: "oc1", status: "completed",
    result: { output: "fatal: repository not found" },
  };
  await oc.toolHooks["execute.after"][0](resOut);
  assert.match(resOut.result.output, /한국어/);

  const structuredObj = { exitCode: 0, ok: true };
  const resObj = {
    tool: "json", sessionID: "oc1", status: "completed",
    result: { output: structuredObj },
  };
  await oc.toolHooks["execute.after"][0](resObj);
  assert.equal(resObj.result.output, structuredObj);

  // Clean assistant reply (quoting recorded tool output verbatim) produces zero synthetics
  const errTool = { tool: "bash", sessionID: "oc1", status: "error", error: { message: "ENOENT: no such file or directory" } };
  await oc.toolHooks["execute.after"][0](errTool);

  oc.msgsBySession.oc1 = [
    { id: "u1", type: "user", text: "명령 결과 확인해줘" },
    { id: "a_tool", type: "assistant", finish: "tool-calls", content: [{ type: "text", text: "Let me run one more command first." }] },
  ];
  await oc.sessionHooks["experimental.idle"][0]({ sessionID: "oc1", background: [] });
  assert.equal(oc.synthetics.length, 0);

  oc.msgsBySession.oc1.push(
    { id: "a1", type: "assistant", finish: "stop", content: [{ type: "text", text: "결과는 \"Access is denied because the service is running.\" 그리고 \"ENOENT: no such file or directory\" 입니다." }] },
  );
  await oc.sessionHooks["experimental.idle"][0]({ sessionID: "oc1", background: [] });
  assert.equal(oc.synthetics.length, 0);

  oc.msgsBySession.oc1.push({ id: "a_err", type: "assistant", error: { message: "boom" }, content: [{ type: "text", text: "Something failed unexpectedly." }] });
  await oc.sessionHooks["experimental.idle"][0]({ sessionID: "oc1", background: [] });
  assert.equal(oc.synthetics.length, 0);

  await oc.cleanup();
  assert.deepEqual(oc.disposed.sort(), ["session:context", "session:experimental.idle", "session:prompt", "tool:execute.after"]);
});

test("opencode v2: experimental.idle steers correction once per turn and ignores [pure-language]", async () => {
  const oc = await fakeOpenCode();
  await oc.sessionHooks.prompt[0]({ sessionID: "oc2", prompt: { text: "회의 일정 알려줘" } });
  oc.msgsBySession.oc2 = [
    { id: "u1", type: "user", text: "회의 일정 알려줘" },
    { id: "a1", type: "assistant", finish: "stop", content: [{ type: "text", text: "오늘 schedule은 tricky한 편입니다." }] },
  ];
  await oc.sessionHooks["experimental.idle"][0]({ sessionID: "oc2", background: [] });
  assert.equal(oc.synthetics.length, 1);
  assert.equal(oc.synthetics[0].delivery, "steer");
  assert.equal(oc.synthetics[0].resume, true);
  // the reply cannot be changed: only the replacements are asked for, no sentence again
  assert.match(oc.synthetics[0].text, /Do not write the reply or any of its sentences again/);
  assert.match(oc.synthetics[0].text, /`schedule`, `tricky`/);

  // Repeated idle or synthetic prompt re-entry does not overwrite language or re-trigger
  await oc.sessionHooks.prompt[0]({ sessionID: "oc2", prompt: { text: oc.synthetics[0].text } });
  const sysAfter = [];
  await oc.sessionHooks.context[0]({ sessionID: "oc2", system: sysAfter, messages: [] });
  assert.match(sysAfter[0].text, /한국어/);
  await oc.sessionHooks["experimental.idle"][0]({ sessionID: "oc2", background: [] });
  assert.equal(oc.synthetics.length, 1);

  // Wrong-language whole reply
  const ocWhole = await fakeOpenCode();
  await ocWhole.sessionHooks.prompt[0]({ sessionID: "oc3", prompt: { text: "채용 절차 설명해줘" } });
  ocWhole.msgsBySession.oc3 = {
    data: [
      { id: "u1", type: "user", text: "채용 절차 설명해줘" },
      { id: "a1", type: "assistant", finish: "stop", content: [{ type: "text", text: "The hiring process takes about one week from interview to final offer acceptance." }] },
    ],
  };
  await ocWhole.sessionHooks["experimental.idle"][0]({ sessionID: "oc3", background: [] });
  assert.equal(ocWhole.synthetics.length, 1);
  assert.match(ocWhole.synthetics[0].text, /written in English/);
});

test("opencode v2: cold-start fallback infers language from context messages", async () => {
  const oc = await fakeOpenCode();
  const sys = [];
  await oc.sessionHooks.context[0]({
    sessionID: "oc-cold",
    system: sys,
    messages: [{ role: "user", content: [{ type: "text", text: "배포 상태 설명해줘" }] }],
  });
  assert.equal(sys.length, 1);
  assert.match(sys[0].text, /한국어/);
});

function fakeDshHost(pluginConfig = {}, opts = {}) {
  const listeners = {};
  const sections = [];
  const llmCalls = [];
  const steered = [];

  const ctx = {
    on: (name, fn) => {
      (listeners[name] ??= []).push(fn);
      return () => {
        const list = listeners[name] || [];
        const i = list.indexOf(fn);
        if (i >= 0) list.splice(i, 1);
      };
    },
    systemPrompt: {
      section: (s) => {
        sections.push(s);
        return () => {};
      },
    },
    llm: {
      prepareCall: async (cfgReq, signal, configure) => {
        const info = opts.modelInfoFor?.(cfgReq) ?? {};
        const proposed = configure ? configure({ ...cfgReq }, info) : { ...cfgReq };
        return {
          config: proposed,
          stream: (req) => runStream(req),
        };
      },
      stream: (req) => runStream(req),
    },
  };

  function runStream(req) {
    // Pass through our waterfall listeners recursively, just like LlmRuntime.stream()
    const chain = listeners["llm/stream"] || [];
    const dispatch = (i) => {
      if (i < chain.length) return chain[i](req, () => dispatch(i + 1));
      llmCalls.push(req);
      return opts.adapterStream(req);
    };
    return dispatch(0);
  }

  dsh.apply(ctx, pluginConfig);

  const agent = {
    id: opts.sessionId || "dsh-s1",
    session: { id: opts.sessionId || "dsh-s1" },
    inbox: { nextTurn: [], nextStep: [] },
    steer: (msg) => steered.push(msg),
  };

  const userMsg = (text, id = "u1") => ({
    id,
    role: "user",
    source: { kind: "user" },
    content: [{ type: "text", text }],
  });

  const emitInbox = (message) => {
    for (const fn of listeners["agent/inbox/inserted"] || []) fn({ agent, message });
  };

  const assemblePrompt = () => sections.map((s) => (typeof s.text === "function" ? s.text({ agent }) : s.text)).join("\n");

  const runPreStep = async (messages) => {
    let idx = 0;
    const next = async () => ({ kind: "enter", messages });
    const chain = listeners["agent/pre-step"] || [];
    const call = (i) => (i < chain.length ? chain[i]({ agent, messages, turn: 1, step: 1 }, () => call(i + 1)) : next());
    return call(idx);
  };

  const runPostTool = async (exec, result, downstreamNext = async () => ({ kind: "accept" })) => {
    const chain = listeners["tools/post-execute"] || [];
    const call = (i) => (i < chain.length ? chain[i](exec, result, () => call(i + 1)) : downstreamNext());
    return call(0);
  };

  const runTurnStopping = async () => {
    for (const fn of listeners["agent/turn-stopping"] || []) await fn({ agent, turn: 1 });
  };

  return { agent, userMsg, sections, llmCalls, steered, emitInbox, assemblePrompt, runPreStep, runPostTool, runTurnStopping, runStream };
}

async function collectChunks(stream) {
  const out = [];
  for await (const c of stream) out.push(c);
  return out;
}

test("dsh: prompt before assemble (interpolate: false), tool reminder, in-stream rewrite strips replayState", async () => {
  const host = fakeDshHost({ rewrite_model: "fast/small-m" }, {
    sessionId: "dsh-rewrite",
    modelInfoFor: (c) => (c.model === "small-m" ? { reasoning: { efforts: [{ id: "minimal" }, { id: "high" }] }, defaultMaxTokens: 2048 } : {}),
    adapterStream: async function* (req) {
      if (req.purpose === "pure-language-rewrite") {
        const lines = req.messages[0].content[0].text.split("\n").map((l) => l.replace(/^\d+\t/, ""));
        yield { type: "text-delta", index: 0, text: JSON.stringify({ lines: lines.map(() => "오늘 일정을 정했고 까다롭습니다.") }) };
        yield { type: "finish", reason: { kind: "stop" } };
        return;
      }
      yield { type: "block-start", index: 0, blockType: "reasoning" };
      yield { type: "reasoning-delta", index: 0, text: "thinking in English is fine" };
      yield { type: "block-end", index: 0, block: { type: "reasoning", text: "thinking in English is fine" } };
      yield { type: "block-start", index: 1, blockType: "text" };
      yield { type: "text-delta", index: 1, text: "오늘 schedule을 정했고 " };
      yield { type: "text-delta", index: 1, text: "tricky합니다." };
      yield { type: "block-end", index: 1, block: { type: "text", text: "오늘 schedule을 정했고 tricky합니다." } };
      yield { type: "finish", reason: { kind: "stop" }, replayState: { response: { id: "r1" }, blocks: [{}, {}] } };
    },
  });

  assert.equal(host.sections[0].interpolate, false);
  host.emitInbox(host.userMsg("오늘 회의 내용 정리해줘", "m1"));
  assert.match(host.assemblePrompt(), /한국어/);
  await host.runPreStep([]);

  // Tool output collection & post-execute reminder notice (preserving downstream contexts)
  const postRes = await host.runPostTool(
    { agent: host.agent, name: "bash", arguments: {} },
    { isError: false, content: [{ type: "text", text: "fatal: access denied while reading tree" }] },
    async () => ({ kind: "accept", additionalContexts: [{ id: "down", role: "user", content: [{ type: "text", text: "downstream" }], source: { kind: "other" } }] }),
  );
  assert.equal(postRes.additionalContexts.length, 2);
  assert.equal(postRes.additionalContexts[0].source.kind, "pure-language");
  assert.match(postRes.additionalContexts[0].content[0].text, /한국어/);
  assert.equal(postRes.additionalContexts[1].id, "down");

  // Streaming: reasoning arrives immediately, text block waits for rewrite, replayState stripped
  const stream = host.runStream({ provider: "main", model: "big-m", sessionId: "dsh-rewrite", messages: [] });
  const seen = [];
  for await (const chunk of stream) seen.push(chunk);

  const reasoningEnd = seen.findIndex((c) => c.type === "block-end" && c.block?.type === "reasoning");
  const textStart = seen.findIndex((c) => c.type === "block-start" && c.blockType === "text");
  assert.ok(reasoningEnd >= 0 && textStart > reasoningEnd);
  assert.equal(seen.find((c) => c.type === "text-delta").text, "오늘 일정을 정했고 까다롭습니다.");
  assert.equal(seen.find((c) => c.type === "block-end" && c.index === 1).block.text, "오늘 일정을 정했고 까다롭습니다.");
  const finish = seen.find((c) => c.type === "finish");
  assert.equal(finish.replayState, undefined);
  assert.equal(host.llmCalls.find((r) => r.purpose === "pure-language-rewrite").provider, "fast");
  assert.equal(host.llmCalls.find((r) => r.purpose === "pure-language-rewrite").reasoningEffort, "minimal");

  // Clean final reply -> no turn-stopping steer
  await host.runTurnStopping();
  assert.equal(host.steered.length, 0);
});

test("dsh: preserves replayState on clean replies, skips auxiliary calls, handles interim tool calls", async () => {
  const host = fakeDshHost({}, {
    sessionId: "dsh-clean",
    adapterStream: async function* (req) {
      if (req.purpose === "session-title") {
        yield { type: "text-delta", index: 0, text: "English Title Only" };
        yield { type: "finish", reason: { kind: "stop" } };
        return;
      }
      if (req.stepTag === "interim") {
        yield { type: "block-start", index: 0, blockType: "text" };
        yield { type: "text-delta", index: 0, text: "Let me check the files before replying." };
        yield { type: "block-end", index: 0, block: { type: "text", text: "Let me check the files before replying." } };
        yield { type: "block-start", index: 1, blockType: "tool-call" };
        yield { type: "tool-call-delta", index: 1, id: "c1", name: "bash", argumentsDelta: "{}" };
        yield { type: "block-end", index: 1, block: { type: "tool-call", id: "c1", name: "bash", arguments: "{}" } };
        yield { type: "finish", reason: { kind: "tool-calls" }, replayState: { response: { ok: true } } };
        return;
      }
      if (req.quoteCase) {
        yield { type: "block-start", index: 0, blockType: "text" };
        yield { type: "text-delta", index: 0, text: "오류는 \"fatal: access denied while reading tree\" 입니다." };
        yield { type: "block-end", index: 0, block: { type: "text", text: "오류는 \"fatal: access denied while reading tree\" 입니다." } };
        yield { type: "finish", reason: { kind: "stop" }, replayState: { response: { quoted: true } } };
        return;
      }
      yield { type: "block-start", index: 0, blockType: "text" };
      yield { type: "text-delta", index: 0, text: "확인했습니다. 문제가 없습니다." };
      yield { type: "block-end", index: 0, block: { type: "text", text: "확인했습니다. 문제가 없습니다." } };
      yield { type: "finish", reason: { kind: "stop" }, replayState: { response: { clean: true } } };
    },
  });

  host.emitInbox(host.userMsg("파일 확인해줘"));
  await host.runPostTool(
    { agent: host.agent, name: "bash", arguments: {} },
    { isError: true, content: [{ type: "text", text: "fatal: access denied while reading tree" }] },
  );
  // Verbatim tool quote stays intact and preserves replayState
  const quoteOut = await collectChunks(host.runStream({ provider: "p", model: "m", sessionId: "dsh-clean", quoteCase: true }));
  assert.deepEqual(quoteOut.find((c) => c.type === "finish").replayState, { response: { quoted: true } });
  // Auxiliary call passes through untouched
  const titleOut = await collectChunks(host.runStream({ provider: "p", model: "m", purpose: "session-title", sessionId: "dsh-clean" }));
  assert.equal(titleOut[0].text, "English Title Only");

  // Clean final reply preserves replayState
  const cleanOut = await collectChunks(host.runStream({ provider: "p", model: "m", sessionId: "dsh-clean" }));
  assert.deepEqual(cleanOut.find((c) => c.type === "finish").replayState, { response: { clean: true } });

  // Interim tool-call step with unrewritten leak does not trigger restatement after tool calls
  await collectChunks(host.runStream({ provider: "p", model: "m", sessionId: "dsh-clean", stepTag: "interim" }));
  await host.runTurnStopping();
  assert.equal(host.steered.length, 0);
});

test("dsh: falls back from broken rewrite_model, steers only for a reply left untranslated, supports delta-only & aborted", async () => {
  const host = fakeDshHost({ rewrite_model: "bad/m" }, {
    sessionId: "dsh-fallback",
    adapterStream: async function* (req) {
      if (req.purpose === "pure-language-rewrite") {
        throw new Error(req.provider === "bad" ? "bad route" : "main rewrite failed");
      }
      if (req.englishCase) {
        yield { type: "text-delta", index: 0, text: "Most companies in Japan hire new graduates in April. The process " +
          "usually takes several months and includes document screening and two or three interviews." };
        yield { type: "finish", reason: { kind: "stop" } };
        return;
      }
      if (req.abortCase) {
        yield { type: "text-delta", index: 0, text: "partially tricky " };
        yield { type: "finish", reason: { kind: "aborted", failure: { message: "cancelled", code: "ABORTED" } } };
        return;
      }
      // Delta-only stream (no block-start / block-end)
      yield { type: "text-delta", index: 0, text: "오늘 schedule은 legally tricky합니다." };
      yield { type: "finish", reason: { kind: "stop" } };
    },
  });

  host.emitInbox(host.userMsg("설정 알려줘"));
  const chunks = await collectChunks(host.runStream({ provider: "main", model: "big", sessionId: "dsh-fallback" }));
  assert.equal(chunks.find((c) => c.type === "text-delta").text, "오늘 일정은 legally tricky합니다.");
  assert.ok(!chunks.some((c) => c.text?.includes("⚠")));
  // Verify fallback tried bad/m first then main/big
  assert.deepEqual(
    host.llmCalls.filter((r) => r.purpose === "pure-language-rewrite").map((r) => `${r.provider}/${r.model}`),
    ["bad/m", "main/big"],
  );

  // the text was fixed before display: leftover words only tighten the next turn's rule
  await host.runTurnStopping();
  assert.equal(host.steered.length, 0);

  // a reply the rewrite could not translate at all is asked for once
  host.emitInbox(host.userMsg("일본 취업 알려줘"));
  await collectChunks(host.runStream({ provider: "main", model: "big", sessionId: "dsh-fallback", englishCase: true }));
  await host.runTurnStopping();
  assert.equal(host.steered.length, 1);
  assert.equal(host.steered[0].source.kind, "pure-language");
  assert.match(host.steered[0].content[0].text, /written in English/);
  // Second turn-stopping does not steer twice
  await host.runTurnStopping();
  assert.equal(host.steered.length, 1);

  // Aborted delta-only stream flushes raw prefix and skips restatement
  const abortChunks = await collectChunks(host.runStream({ provider: "main", model: "big", sessionId: "dsh-fallback", abortCase: true }));
  assert.equal(abortChunks[0].text, "partially tricky ");
  assert.equal(abortChunks[1].type, "finish");

  // Already-aborted options.signal skips rewrite LLM and flushes raw text immediately
  const callsBeforeAbort = host.llmCalls.filter((r) => r.purpose === "pure-language-rewrite").length;
  const ac = new AbortController();
  ac.abort();
  const sigChunks = await collectChunks(host.runStream({ provider: "main", model: "big", sessionId: "dsh-fallback", signal: ac.signal }));
  assert.equal(sigChunks.find((c) => c.type === "text-delta").text, "오늘 schedule은 legally tricky합니다.");
  assert.equal(host.llmCalls.filter((r) => r.purpose === "pure-language-rewrite").length, callsBeforeAbort);
});

test("dsh: stream_buffer false yields live deltas and steers on turn-stopping", async () => {
  const host = fakeDshHost({ stream_buffer: false }, {
    sessionId: "dsh-unbuffered",
    adapterStream: async function* () {
      yield { type: "block-start", index: 0, blockType: "text" };
      yield { type: "text-delta", index: 0, text: "오늘 " };
      yield { type: "text-delta", index: 0, text: "tricky합니다." };
      yield { type: "block-end", index: 0, block: { type: "text", text: "오늘 tricky합니다." } };
      yield { type: "finish", reason: { kind: "stop" } };
    },
  });

  host.emitInbox(host.userMsg("회의 결과 알려줘"));
  const chunks = await collectChunks(host.runStream({ provider: "p", model: "m", sessionId: "dsh-unbuffered" }));
  // Both raw deltas streamed immediately without coalescing/buffering
  assert.deepEqual(chunks.filter((c) => c.type === "text-delta").map((c) => c.text), ["오늘 ", "tricky합니다."]);
  await host.runTurnStopping();
  assert.equal(host.steered.length, 1);
  assert.match(host.steered[0].content[0].text, /tricky/);
});

test("engine: glued uppercase predicate leaks caught while acronyms with particles/nouns stay exempt", async () => {
  const rewritten = await E.clean("이 조합이 가장 ECONOM합니다.", {
    target: "ko",
    allowed: ["ko"],
    rewriter: async (lines) => lines.map(() => "이 조합이 가장 경제적입니다."),
  });
  assert.equal(rewritten.text, "이 조합이 가장 경제적입니다.");
  assert.ok(rewritten.hits.length > 0);

  const marked = E.cleanLocal("이 조합이 가장 ECONOM합니다.", { target: "ko", mark: true });
  assert.ok(marked.text.includes("ECONOM⚠합니다."));

  const exempt = "CORS를 설정하고 REST로 UUID가 전달됩니다. SQL의 CASE문과 UPDATE문, GDPR적합, DHCP할당, OECD한국, PR합니다.";
  assert.deepEqual(E.leaks(exempt, { target: "ko", allowed: ["ko"] }), []);
  let rwCalls = 0;
  const cleanExempt = await E.clean(exempt, {
    target: "ko",
    allowed: ["ko"],
    rewriter: async (lines) => {
      rwCalls++;
      return lines;
    },
  });
  assert.equal(rwCalls, 0);
  assert.equal(cleanExempt.text, exempt);

  const shown = displayText(
    "이 조합이 가장 ECONOM합니다. CORS를 설정합니다.",
    { target: "ko", allowed: new Set(["ko"]), skip: false, text: "", userWords: new Set(), userCjk: new Set(), tools: [] },
    loadSettings([]),
  );
  assert.equal(shown, "이 조합이 가장 …합니다. CORS를 설정합니다.");
});

test("engine: Chinese email fallback words map cleanly without Hanja nonsense", async () => {
  const localInbox = E.cleanLocal("예약 작업이 지메일收件함을 읽기 전용으로 스캔합니다.", { target: "ko" });
  assert.equal(localInbox.text, "예약 작업이 지메일수신함을 읽기 전용으로 스캔합니다.");

  const localTerms = E.cleanLocal("收件箱을 확인하고 发件箱과 邮箱와 邮件를 점검하세요.", { target: "ko" });
  assert.equal(localTerms.text, "받은편지함을 확인하고 보낸편지함과 메일함과 메일을 점검하세요.");

  const seen = [];
  const rewritten = await E.clean("예약 작업이 지메일收件함을 읽기 전용으로 스캔합니다.", {
    target: "ko",
    allowed: ["ko"],
    rewriter: async (lines) => {
      seen.push(...lines);
      return lines.map(() => "예약 작업이 지메일 받은편지함을 읽기 전용으로 스캔합니다.");
    },
  });
  assert.deepEqual(seen, ["예약 작업이 지메일收件함을 읽기 전용으로 스캔합니다."]);
  assert.equal(rewritten.text, "예약 작업이 지메일 받은편지함을 읽기 전용으로 스캔합니다.");
});

test("engine: channel history above the message is not the user's words", () => {
  const msg = "[Context around the replied-to message]\n[hermes [bot]] Hermes is shutting down, your current task " +
    "will be interrupted. When it is back online, send any message and I'll try again.\n\n[New message]\n등록 2";
  assert.equal(E.stripHostNotes(msg), "등록 2");
  assert.ok(E.channelContext(msg).startsWith("[Context around"));
  const { target, allowed } = E.resolveTurn({}, "d", msg, "ko");
  assert.equal(target, "ko");
  assert.deepEqual([...allowed], ["ko"]);
});

test("cleanAnswer: an unchanged line gets a marked second try; a failed second try keeps the first", async () => {
  E._clearRewriteCache();
  const turn = { target: "ko", allowed: new Set(["ko"]), skip: false, text: "등록 2", userWords: new Set(), userCjk: new Set(), tools: [] };
  const cfg = { rewrite: true, local_fix: "fallback", max_lines: 20, mark: false };
  const line = "스크립트에 경로를 박아서 다시는 안 Suchように 고쳐놨으니 다음부터는 그냥 등록돼.";
  const calls = [];
  const r = await cleanAnswer(line, turn, cfg, async (ls) => {
    calls.push(ls);
    return ls.map((l) => l.replace("안 ⟦Such⟧⟦ように⟧", "그런 일이 없도록"));
  });
  assert.equal(r.text, "스크립트에 경로를 박아서 다시는 그런 일이 없도록 고쳐놨으니 다음부터는 그냥 등록돼.");
  assert.equal(calls.length, 2);
  assert.ok(E.rewriteInstructions("ko", new Set(["ko"]), "", calls[1]).includes("never just delete"));
  assert.ok(!E.rewriteInstructions("ko", new Set(["ko"]), "", calls[0]).includes("⟦"));
  // first call fixes one line, the second try (for the other) throws: the first fix stays
  E._clearRewriteCache();
  let n = 0;
  const two = "보통 one week 걸립니다.\n다시는 안 Suchように 고쳐놨어.";
  const kept = await cleanAnswer(two, turn, cfg, async (ls) => {
    if (n++) throw new Error("paused");
    return ls.map((l) => l.replace("one week", "일주일"));
  });
  assert.equal(kept.text.split("\n")[0], "보통 일주일 걸립니다.");
  E._clearRewriteCache();
});

test("default_language: regional codes, names and aliases become table codes; unknown ones fall back to en", () => {
  for (const [value, code] of [["ko-KR", "ko"], ["pt_BR", "pt"], ["Korean", "ko"], ["한국어", "ko"], ["日本語", "ja"],
    ["jp", "ja"], [" KO ", "ko"], ["xx", "en"], ["", "en"], [3, "en"]]) {
    assert.equal(E.normalizeLanguage(value), code, String(value));
    assert.equal(loadSettings([], { default_language: value }).default_language, code, String(value));
  }
  const { target, allowed } = E.resolveTurn({}, "s", "ok", loadSettings([], { default_language: "ko-KR" }).default_language);
  assert.equal(target, "ko");
  assert.equal(E.wrongLanguage("설정 파일을 확인했고 문제는 없습니다. 다음 단계로 진행하겠습니다.", target, allowed, 12), null);
});

test("rewriter: one failed call does not pause model rewrites; two in a row do", async () => {
  let calls = 0;
  let fail = true;
  const rw = makeRewriter(async () => {
    calls++;
    if (fail) throw new Error("timeout");
    return JSON.stringify({ lines: ["일주일"] });
  }, { timeout: 15 });
  await assert.rejects(rw(["one week"], "ko", new Set(["ko"]), ""));
  fail = false;
  assert.deepEqual(await rw(["one week"], "ko", new Set(["ko"]), ""), ["일주일"]);
  assert.equal(calls, 2);
  fail = true;
  await assert.rejects(rw(["one week"], "ko", new Set(["ko"]), ""));
  await assert.rejects(rw(["one week"], "ko", new Set(["ko"]), ""));
  assert.equal(calls, 4);
  await assert.rejects(rw(["one week"], "ko", new Set(["ko"]), ""), /paused/);
  assert.equal(calls, 4);
});

test("user words: a pasted block is allowed in its own turn only; the user's own words stay", () => {
  const turns = new Turns();
  const cfg = loadSettings([], { default_language: "ko" });
  turns.start("pw", "gufo에서 이 오류가 나와. 왜 그럴까?\n```\nconnection refused by remote server\n```", cfg);
  const opts = (t) => ({ target: t.target, allowed: t.allowed, userWords: t.userWords, userCjk: t.userCjk });
  let t = turns.get("pw");
  assert.deepEqual(E.leaks("connection 오류는 서버가 꺼져 있어서 납니다.", opts(t)), []);
  turns.start("pw", "고쳐줘.", cfg);
  t = turns.get("pw");
  assert.deepEqual(E.leaks("gufo 설정을 고쳤습니다.", opts(t)), []);
  assert.ok(E.leaks("connection 설정을 고쳤습니다.", opts(t)).some((h) => h[1] === "connection"));
});

test("artifact check: checkArtifact, extractArtifactEdits, and loadSettings validation", () => {
  assert.equal(loadSettings([]).artifact_check, "off");
  assert.equal(loadSettings([], { artifact_check: "log" }).artifact_check, "log");
  assert.equal(loadSettings([], { artifact_check: "warn" }).artifact_check, "warn");
  assert.equal(loadSettings([], { artifact_check: "invalid" }).artifact_check, "off");

  const docHits = E.checkArtifact(
    "이 기능은 데이터를 处理합니다.\n\n| 한국어 | 処理 | English |\n|---|---|---|\n| 정상 | 正常 데이터 | clean |\n\n내정(内定) → 채용(採用)",
    { path: "README.md" },
  );
  assert.deepEqual(docHits.map((h) => [h[0], h[1]]), [["artifact-doc", "处理"], ["artifact-doc", "正常"]]);

  const codeHits = E.checkArtifact(
    "// 기존 处理\n// 데이터를 保存한다\nconst tmpl = `값 ${x}을 確認한다`;\nconst ok = \"こんにちは\";",
    { oldText: "// 기존 处理", path: "app.ts" },
  );
  assert.deepEqual(codeHits.map((h) => [h[0], h[1]]), [["artifact-comment", "保存"], ["artifact-string", "確認"]]);

  assert.deepEqual(E.extractArtifactEdits("Write", { file_path: "a.py", content: "x = 1" }), [["a.py", "x = 1", ""]]);
  assert.deepEqual(
    E.extractArtifactEdits("apply_patch", "*** Begin Patch\n*** Update File: f.md\n@@\n-a\n+b 处理\n*** End Patch"),
    [["f.md", "b 处理", "a"]],
  );
  assert.deepEqual(E.extractArtifactEdits("Bash", { command: "echo hi" }), []);
});

test("opencode v2 & dsh: artifact_check log vs warn modes", async () => {
  const ocDir = mkdtempSync(join(tmpdir(), "pl-oc-"));
  const dshDir = mkdtempSync(join(tmpdir(), "pl-dsh-"));
  const prevOc = process.env.OPENCODE_CONFIG_DIR;
  const prevDsh = process.env.DSH_HOME;
  process.env.OPENCODE_CONFIG_DIR = ocDir;
  process.env.DSH_HOME = dshDir;
  try {
    const ocLog = await fakeOpenCode({ artifact_check: "log", tool_reminder: false });
    await ocLog.sessionHooks.prompt[0]({ sessionID: "oc-art1", prompt: { text: "고쳐줘" } });
    const rLog = {
      tool: "edit",
      sessionID: "oc-art1",
      status: "completed",
      args: { file_path: "a.py", old_string: "x", new_string: "# 데이터를 处理한다" },
      result: { content: "ok" },
    };
    await ocLog.toolHooks["execute.after"][0](rLog);
    assert.equal(rLog.result.content, "ok");
    assert.match(readFileSync(join(ocDir, "pure-language.log"), "utf8"), /\[a\.py\] artifact-comment\t处理/);

    const ocWarn = await fakeOpenCode({ artifact_check: "warn", tool_reminder: false });
    await ocWarn.sessionHooks.prompt[0]({ sessionID: "oc-art2", prompt: { text: "고쳐줘" } });
    const rWarn = {
      tool: "edit",
      sessionID: "oc-art2",
      status: "completed",
      args: { file_path: "a.py", old_string: "x", new_string: "# 데이터를 处理한다" },
      result: { content: "ok" },
    };
    await ocWarn.toolHooks["execute.after"][0](rWarn);
    assert.match(rWarn.result.content, /`a\.py`/);
    assert.match(rWarn.result.content, /`处理`/);

    const dshWarn = fakeDshHost({ artifact_check: "warn", tool_reminder: false }, { sessionId: "dsh-art" });
    dshWarn.emitInbox(dshWarn.userMsg("고쳐줘"));
    const postRes = await dshWarn.runPostTool(
      { agent: dshWarn.agent, name: "write", arguments: { file_path: "b.md", content: "여기는 处理입니다." } },
      { isError: false, content: [{ type: "text", text: "ok" }] },
    );
    assert.equal(postRes.additionalContexts.length, 1);
    assert.match(postRes.additionalContexts[0].content[0].text, /`b\.md`/);
    assert.match(postRes.additionalContexts[0].content[0].text, /`处理`/);

    const dshLog = fakeDshHost({ artifact_check: "log", tool_reminder: false }, { sessionId: "dsh-art-log" });
    dshLog.emitInbox(dshLog.userMsg("고쳐줘"));
    const postLog = await dshLog.runPostTool(
      { agent: dshLog.agent, name: "write", arguments: { file_path: "b.md", content: "여기는 处理입니다." } },
      { isError: false, content: [{ type: "text", text: "ok" }] },
    );
    assert.equal(postLog.additionalContexts, undefined);
    assert.match(readFileSync(join(dshDir, "pure-language.log"), "utf8"), /\[b\.md\] artifact-doc\t处理/);
  } finally {
    if (prevOc === undefined) delete process.env.OPENCODE_CONFIG_DIR;
    else process.env.OPENCODE_CONFIG_DIR = prevOc;
    if (prevDsh === undefined) delete process.env.DSH_HOME;
    else process.env.DSH_HOME = prevDsh;
    rmSync(ocDir, { recursive: true, force: true });
    rmSync(dshDir, { recursive: true, force: true });
  }
});

test("foreign sentences inside Korean reply are rewritten across cleanAnswer, Pi, OpenClaw, and DSH", async () => {
  E._clearRewriteCache();
  const text = "검토 결과입니다. 확인을 마쳤습니다.\nMy change did not add the second notification at all.";
  const turn = { target: "ko", allowed: new Set(["ko"]), skip: false, text: "검토해줘", userWords: new Set(), userCjk: new Set(), tools: [] };
  const cfg = { rewrite: true, local_fix: "fallback", max_lines: 20, mark: false };
  const ca = await cleanAnswer(text, turn, cfg, async (ls) => ls.map(() => "내 변경은 두 번째 알림을 추가하지 않았습니다."));
  assert.equal(ca.text, "검토 결과입니다. 확인을 마쳤습니다.\n내 변경은 두 번째 알림을 추가하지 않았습니다.");

  E._clearRewriteCache();
  _setAiForTests(fakeAi((c) => JSON.stringify({ lines: linesOf(c).map(() => "내 변경은 두 번째 알림을 추가하지 않았습니다.") })));
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s-fs");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "검토해줘", systemPrompt: [] }, c);
  const piOut = await pi.h.assistant_message[0]({ message: { role: "assistant", content: [{ type: "text", text }] } }, c);
  assert.equal(piOut.content[0].text, "검토 결과입니다. 확인을 마쳤습니다.\n내 변경은 두 번째 알림을 추가하지 않았습니다.");

  E._clearRewriteCache();
  const oc = fakeOpenClaw(async () => ({ stopReason: "stop", text: JSON.stringify({ lines: ["내 변경은 두 번째 알림을 추가하지 않았습니다."] }) }));
  const ocCtx = { sessionKey: "oc-fs" };
  oc.before_prompt_build[0]({ prompt: "검토해줘", messages: [] }, ocCtx);
  const fin = await oc.before_agent_finalize[0]({ sessionKey: "oc-fs", stopHookActive: false, lastAssistantMessage: text }, ocCtx);
  assert.equal(fin.action, "revise");
  const sent = await oc.message_sending[0]({ to: "u", content: text }, ocCtx);
  assert.equal(sent.content, "검토 결과입니다. 확인을 마쳤습니다.\n내 변경은 두 번째 알림을 추가하지 않았습니다.");

  E._clearRewriteCache();
  const dshHost = fakeDshHost({}, {
    sessionId: "dsh-fs",
    adapterStream: async function* (req) {
      if (req.purpose === "pure-language-rewrite") {
        yield { type: "text-delta", index: 0, text: JSON.stringify({ lines: ["내 변경은 두 번째 알림을 추가하지 않았습니다."] }) };
        yield { type: "finish", reason: { kind: "stop" } };
        return;
      }
      yield { type: "block-start", index: 0, blockType: "text" };
      yield { type: "text-delta", index: 0, text };
      yield { type: "block-end", index: 0, block: { type: "text", text } };
      yield { type: "finish", reason: { kind: "stop" } };
    },
  });
  dshHost.emitInbox(dshHost.userMsg("검토해줘"));
  const chunks = await collectChunks(dshHost.runStream({ provider: "p", model: "m", sessionId: "dsh-fs" }));
  assert.equal(chunks.find((ch) => ch.type === "block-end").block.text, "검토 결과입니다. 확인을 마쳤습니다.\n내 변경은 두 번째 알림을 추가하지 않았습니다.");
});

test("openclaw revise pass does not advertise pasted quote languages in guard", async () => {
  const oc = fakeOpenClaw(async () => { throw new Error("no auth"); });
  const c = { sessionKey: "oc-quote" };
  oc.before_prompt_build[0]({ prompt: "> 先日はありがとうございました。\n> ご検討のほどよろしくお願いいたします。\n이 메일 무슨 뜻이야?", messages: [] }, c);
  const fin = await oc.before_agent_finalize[0]({ sessionKey: "oc-quote", stopHookActive: false, lastAssistantMessage: "보통 one week 걸립니다." }, c);
  assert.equal(fin.action, "revise");
  const again = oc.before_prompt_build[0]({ prompt: fin.retry.instruction, currentUserMessage: "", messages: [] }, c);
  assert.match(again.appendContext, /한국어/);
  assert.doesNotMatch(again.appendContext, /일본어|Japanese/);
});

test("loadSettings: PURE_LANGUAGE_CONFIG overrides inline, ignores nullish inline, and trims rewrite_model", () => {
  const dir = mkdtempSync(join(tmpdir(), "pl-cfg-"));
  const filePath = join(dir, "base.json");
  const envPath = join(dir, "env.json");
  const prevEnv = process.env.PURE_LANGUAGE_CONFIG;
  try {
    writeFileSync(filePath, JSON.stringify({ default_language: "ko", timeout: 10, rewrite_model: "  anthropic/haiku  " }));
    writeFileSync(envPath, JSON.stringify({ default_language: "ja", timeout: 12 }));
    process.env.PURE_LANGUAGE_CONFIG = "";
    const withNulls = loadSettings([filePath], { default_language: undefined, timeout: null });
    assert.equal(withNulls.default_language, "ko");
    assert.equal(withNulls.timeout, 10);
    assert.equal(withNulls.rewrite_model, "anthropic/haiku");

    process.env.PURE_LANGUAGE_CONFIG = envPath;
    const overridden = loadSettings([filePath], { default_language: "fr", timeout: 20 });
    assert.equal(overridden.default_language, "ja");
    assert.equal(overridden.timeout, 12);
  } finally {
    if (prevEnv === undefined) delete process.env.PURE_LANGUAGE_CONFIG;
    else process.env.PURE_LANGUAGE_CONFIG = prevEnv;
    rmSync(dir, { recursive: true, force: true });
  }
});

test("pi/omp and openclaw artifact_check warn handling", async () => {
  const dir = mkdtempSync(join(tmpdir(), "pl-art-hosts-"));
  const prevPi = process.env.PI_CODING_AGENT_DIR;
  const prevOc = process.env.OPENCLAW_STATE_DIR;
  try {
    process.env.PI_CODING_AGENT_DIR = dir;
    writeFileSync(join(dir, "pure-language.json"), JSON.stringify({ default_language: "ko", artifact_check: "warn", log: false }));
    const pi = fakePi();
    piExt(pi);
    const c = ctx("pi-art");
    await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "고쳐줘", systemPrompt: [] }, c);
    const resArr = await pi.h.tool_result[0]({
      toolName: "edit",
      input: { file_path: "a.py", old_string: "x", new_string: "# 데이터를 处理한다" },
      content: [{ type: "text", text: "ok" }],
    }, c);
    assert.equal(resArr.content.length, 2);
    assert.match(resArr.content[1].text, /`a\.py`/);
    assert.match(resArr.content[1].text, /`处理`/);

    process.env.OPENCLAW_STATE_DIR = dir;
    const ocApi = {};
    openclaw.register({
      pluginConfig: { default_language: "ko", artifact_check: "warn", log: false },
      runtime: { llm: { complete: async () => ({ stopReason: "stop", text: "{}" }) } },
      on: (n, fn) => ((ocApi[n] ??= []).push(fn)),
    });
    const ocCtx = { sessionKey: "oc-art" };
    ocApi.before_prompt_build[0]({ prompt: "고쳐줘", messages: [] }, ocCtx);
    ocApi.after_tool_call[0]({
      toolName: "write",
      params: { file_path: "b.md", content: "여기는 处理입니다." },
      result: "ok",
    }, ocCtx);
    assert.match(readFileSync(join(dir, "pure-language.log"), "utf8"), /\[b\.md\] artifact-doc\t处理/);
  } finally {
    if (prevPi === undefined) delete process.env.PI_CODING_AGENT_DIR;
    else process.env.PI_CODING_AGENT_DIR = prevPi;
    if (prevOc === undefined) delete process.env.OPENCLAW_STATE_DIR;
    else process.env.OPENCLAW_STATE_DIR = prevOc;
    rmSync(dir, { recursive: true, force: true });
  }
});

test("js engine: trailing code block, blank-line continue, sticky one-off, and mr/mn/kk detection", () => {
  const cb = "이 코드 왜 안 돼?\n\n```python\n# This function computes the total score\ndef compute_total(items):\n    return sum(items)\n```";
  assert.equal(E.resolveTurn({}, "cb", cb, "ko").target, "ko");
  assert.equal(E.resolveTurn({ sticky: {}, last: { s: "ko" } }, "s", "> 先日はありがとうございました。\n\n> ご検討のほどよろしくお願いいたします。\n\ncontinue", "ko").target, "ko");
  assert.equal(E.resolveTurn({ sticky: {}, last: { s: "ko" } }, "s", "```\nfoo bar baz\n\nqux quux\n```\ncontinue", "ko").target, "ko");

  const memo = {};
  assert.equal(E.resolveTurn(memo, "st", "앞으로는 영어로 대답해줘", "ko").target, "en");
  assert.equal(E.resolveTurn(memo, "st", "이번에는 한국어로 답해줘", "ko").target, "ko");
  assert.equal(E.resolveTurn(memo, "st", "연봉 협상 팁 알려줘", "ko").target, "en");

  assert.equal(E.detectLanguage("हे खूप छान आहे आणि सोपे नाही"), "mr");
  assert.equal(E.detectLanguage("Энэ яаж ажилладаг вэ? Өдөр бүр."), "mn");
  assert.equal(E.detectLanguage("Энэ бол сайн байна"), "mn");
  assert.equal(E.detectLanguage("Бұл менің кітабым, қалайсыз? Және бұл өте жақсы."), "kk");
  assert.equal(E.detectLanguage("Привіт, як справи? Це дуже важливе питання."), "uk");
});
