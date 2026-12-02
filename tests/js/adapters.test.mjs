// Adapter tests with fake hosts: node --test tests/js/
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { homedir } from "node:os";
import { join } from "node:path";
import piExt, { _setAiForTests, _agentDirs } from "../../js/pi-extension.mjs";
import openclaw from "../../js/openclaw.mjs";
import * as E from "../../js/engine.mjs";
import { _resetPause, Turns, cleanAnswer, displayText } from "../../js/common.mjs";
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

test("pi family: no model available -> local fixes, then one restatement request", async () => {
  _setAiForTests(null);
  const pi = fakePi();
  piExt(pi);
  const c = ctx("s3");
  await pi.h.before_agent_start[0]({ reason: "prompt", prompt: "일본 취업 절차를 알려줘", systemPrompt: [] }, c);
  const text = "日本の中途採用에서는 承諾書를 요구합니다. 취소理由是 legally 검토 needed 합니다.";
  const out = await pi.h.message_end[0]({ message: { role: "assistant", content: [{ type: "text", text }] } }, c);
  assert.ok(!out || !out.message.content[0].text.includes("⚠"));
  const r = await pi.h.agent_before_settle[0]({ entries: [] }, c);
  assert.equal(r.continue, true);
  assert.equal(r.entries[0].customType, "pure-language");
  assert.match(r.entries[0].content, /Restate only the sentences/);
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
  const cfg = loadSettings([], { timeout: true, max_lines: 14, stop_min_hits: "", rewrite: "false", stop_action: "bad", mark: "yes" });
  assert.equal(cfg.timeout, 15);
  assert.equal(cfg.max_lines, 14);
  assert.equal(cfg.stop_min_hits, 1);
  assert.equal(cfg.rewrite, true);
  assert.equal(cfg.stop_action, "rewrite");
  assert.equal(cfg.mark, false);
});
