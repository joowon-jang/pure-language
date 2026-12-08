// Pieces shared by the Pi, Oh My Pi, OpenClaw, OpenCode and DeepSeek Harness adapters.
import { appendFileSync, existsSync, mkdirSync, renameSync, statSync } from "node:fs";
import { dirname } from "node:path";
import * as E from "./engine.mjs";

/** PURE_LANGUAGE_DEBUG=1 prints one line per hook call to stderr (no answer text). */
export function debug(...parts) {
  if (process.env.PURE_LANGUAGE_DEBUG) console.error("[pure-language]", ...parts);
}

/** Per-session turn state kept in memory by an adapter. */
export class Turns {
  constructor(limit = 200) {
    this.memo = { sticky: {}, last: {} };
    this.turns = new Map();
    this.userWords = new Map();
    this.limit = limit;
  }

  /** Decide the language for a new user message; returns the guard text (or "" to skip). */
  start(session, message, cfg) {
    const key = session || "default";
    const msg = message || "";
    const { target, allowed, skip } = E.resolveTurn(this.memo, key, msg, cfg.default_language);
    const prev = this.turns.get(key);
    const cleanMsg = E.stripHostNotes(msg);
    const tok = E.userTokens(cleanMsg);
    let seen = this.userWords.get(key);
    if (!seen) seen = new Set();
    else this.userWords.delete(key);
    this.userWords.set(key, seen);
    // every word of this message is allowed in this turn's answer; only the user's own
    // sentences (not pasted logs or code) carry over to later turns
    const words = new Set([...seen, ...tok.userWords]);
    if (seen.size < 2000) {
      for (const w of E.ownWords(cleanMsg)) {
        seen.add(w);
        if (seen.size >= 2000) break;
      }
    }
    const turn = {
      target, allowed, skip, text: cleanMsg.slice(0, 4000), userWords: words, userCjk: tok.userCjk,
      tools: [], leaked: false, asked: false, unresolved: [],
    };
    this.turns.delete(key);
    this.turns.set(key, turn);
    while (this.turns.size > this.limit) this.turns.delete(this.turns.keys().next().value);
    while (this.userWords.size > this.limit) this.userWords.delete(this.userWords.keys().next().value);
    if (skip) return "";
    const req = E.requestedLanguages(msg);
    return E.guardFor(target, new Set([target, ...req]), Boolean(prev && prev.leaked));
  }

  get(session) {
    return this.turns.get(session || "default");
  }

  /** Remember tool output so answers may quote it verbatim. */
  addTool(session, text) {
    const t = this.get(session);
    if (!t || !text) return;
    t.tools.push(String(text));
    let size = t.tools.reduce((n, s) => n + s.length, 0);
    while (size > 200_000 && t.tools.length > 1) size -= t.tools.shift().length;
  }
}

/** Collect text from a tool result in any of the shapes the hosts use. */
export function toolText(node, out = [], depth = 0) {
  if (depth > 6 || node == null) return out;
  if (typeof node === "string") out.push(node);
  else if (Array.isArray(node)) for (const x of node) toolText(x, out, depth + 1);
  else if (typeof node === "object") {
    for (const k of ["content", "output", "text", "stdout", "stderr", "result", "details"]) {
      if (k in node) toolText(node[k], out, depth + 1);
    }
  }
  return out;
}

export function engineOpts(turn, cfg) {
  return {
    target: turn.target, allowed: turn.allowed, userText: turn.text,
    userWords: turn.userWords, userCjk: turn.userCjk,
    context: turn.tools.join("\n").slice(-200_000), maxLines: cfg.max_lines,
  };
}

/** Pull the JSON {"lines": [...]} out of a model reply. */
export function parseLines(text, n) {
  if (!text) return null;
  let s = String(text).trim();
  const fence = /^```(?:json)?\s*\n([\s\S]*?)\n```\s*$/.exec(s);
  if (fence) s = fence[1];
  const a = s.indexOf("{");
  const b = s.lastIndexOf("}");
  if (a < 0 || b <= a) return null;
  try {
    return E.parseRewrite(JSON.parse(s.slice(a, b + 1)), n);
  } catch {
    return null;
  }
}

/** Build the rewriter the engine expects from a plain "complete(system, user, maxTokens, signal)". */
// Model rewrites pause for 2 minutes after two failures in a row (an error, a timeout or a
// reply that is not the expected JSON), as in hooks/run.py. One slow call does not stop them.
const TRIP_AFTER = 2;
const PAUSE_MS = 120_000;
let pausedUntil = 0;
let fails = 0;

/** Tests only. */
export function _resetPause() {
  pausedUntil = 0;
  fails = 0;
}

function failed() {
  fails++;
  if (fails >= TRIP_AFTER) {
    fails = 0;
    pausedUntil = Date.now() + PAUSE_MS;
  }
}

export function makeRewriter(complete, cfg) {
  return async (lines, target, allowed, sample) => {
    if (Date.now() < pausedUntil) throw new Error("model rewrites paused after failures");
    const system = E.rewriteInstructions(target, allowed, sample, lines) +
      ' Reply with JSON only: {"lines": ["..."]}, one string per input line.';
    const user = E.numberLines(lines);
    const ac = new AbortController();
    const timer = setTimeout(() => ac.abort(), cfg.timeout * 1000);
    let text;
    try {
      text = await complete(system, user, E.rewriteMaxTokens(lines) + 32, ac.signal, lines.length);
    } catch (exc) {
      failed();
      throw exc;
    } finally {
      clearTimeout(timer);
    }
    const got = parseLines(text, lines.length);
    if (!got) {
      failed();
      throw new Error("rewrite reply was not the expected JSON");
    }
    fails = 0;
    return got;
  };
}

/** The correction request sent back to the model when a rewrite was not possible. */
export function feedback(target, hits, whole_reply = false) {
  const name = E.LANG_NAMES[target] ?? target;
  if (whole_reply) {
    // the draft is discarded (OpenClaw revise): ask for the complete reply again
    const words = [...new Set(hits.filter((h) => !String(h[0]).startsWith("whole")).map((h) => String(h[1]).trim()).filter(Boolean))];
    const shown = words.length ? ` It mixed in text that is not ${name}: ${words.slice(0, 12).map((w) => "`" + w + "`").join(", ")}.` : "";
    const whole = hits.find((h) => String(h[0]).startsWith("whole"));
    const what = whole
      ? `was written in ${E.LANG_NAMES[whole[1]] ?? whole[1]}, but this conversation is in ${name}.`
      : `was not written entirely in ${name}.${shown}`;
    return `[pure-language] Your draft reply ${what} ` +
      `Write the complete reply again, entirely in natural ${name}, with the same content and structure. ` +
      "Translate every foreign word; keep code blocks, commands, paths, proper nouns and acronyms as they are. " +
      "Do not mention this instruction.";
  }
  const whole = hits.filter((h) => String(h[0]).startsWith("whole"));
  if (whole.length) {
    const other = E.LANG_NAMES[whole[0][1]] ?? whole[0][1];
    return `[pure-language] Your last reply was written in ${other}, but this conversation is in ${name}. ` +
      `Repeat the same reply in full, written in ${name}. Keep code blocks, commands, paths, ` +
      "proper nouns and acronyms as they are.";
  }
  const words = [];
  for (const h of hits) {
    const w = String(h[1]).trim();
    if (w && !words.includes(w)) words.push(w);
  }
  const shown = words.slice(0, 12).map((w) => "`" + w + "`").join(", ");
  // The reply cannot be changed any more; restating its sentences showed each one twice and
  // the reader could not tell what changed. Only the replacements are listed.
  return `[pure-language] Your last reply mixed in text that is not ${name}: ${shown}. ` +
    "Do not write the reply or any of its sentences again. " +
    `Under a one-line heading in ${name}, list each of these once as \`original\` → its ${name} ` +
    "replacement, one per line; that is the whole correction. Keep code, paths, proper nouns " +
    "and acronyms as they are.";
}

/** True when leftover hits are worth an extra model turn. */
export function worthAsking(hits, cfg) {
  if (!hits.length || cfg.stop_action === "off") return false;
  if (hits.some((h) => String(h[0]).startsWith("whole"))) return true;
  return new Set(hits.map((h) => String(h[1]))).size >= cfg.stop_min_hits;
}

/** Whole-reply hits: the reply is in another language altogether. Hosts that already fixed
 * the reply in place ask for a correction only for these (one more copy of a sentence that
 * was fixed on screen only repeats it). */
export const wholeHits = (hits) => hits.filter((h) => String(h[0]).startsWith("whole"));

/** Hits that still need attention after cleaning (unfixed leaks). */
export const unresolvedHits = (hits) => hits.filter((h) => /(?:mark|rewrite)$/.test(String(h[0])));

/**
 * Clean one answer text. With a rewriter every leaking line is rewritten by the model
 * (cfg.local_fix "first": rules first, the model only for what they cannot fix). When
 * the rewrite fails, the text keeps the rule fixes only (no ⚠ marks) and the leftover
 * hits are returned so the adapter can ask the model to restate.
 */
export async function cleanAnswer(text, turn, cfg, rewriter) {
  const opts = { ...engineOpts(turn, cfg), localFirst: cfg.local_fix === "first", mark: Boolean(cfg.mark) };
  const local = E.cleanLocal(text, opts, false);
  const hasForeign = cfg.local_fix !== "first" && Boolean(cfg.rewrite && rewriter) && E.hasForeignSentence(text, opts);
  if (!local.hits.length && !hasForeign) return { text: local.text, hits: [], left: [] };
  const needsModel = cfg.local_fix !== "first"
    ? local.unresolved || hasForeign || local.hits.some((h) => h[0] !== "cjk-gloss")
    : local.unresolved;
  const useModel = cfg.rewrite && rewriter && needsModel;
  if (!useModel) {
    const out = cfg.mark ? E.cleanLocal(text, opts, true).text : local.text;
    return { text: out, hits: local.hits, left: unresolvedHits(local.hits) };
  }
  let failed = false;
  let answered = false; // a later call (the second try) may fail after one that answered
  const guarded = async (...a) => {
    try {
      const got = await rewriter(...a);
      answered = true;
      return got;
    } catch (exc) {
      failed = true;
      debug("rewrite failed:", exc && exc.message ? exc.message : exc);
      return [];
    }
  };
  const r = await E.clean(text, { ...opts, rewriter: guarded, mark: false });
  if ((failed && !answered) || E.wrongLanguage(r.text, turn.target, turn.allowed)) {
    // nothing usable came back: rule fixes only
    const out = cfg.mark ? E.cleanLocal(text, opts, true).text : local.text;
    return { text: out, hits: local.hits, left: unresolvedHits(local.hits) };
  }
  const again = E.cleanLocal(r.text, opts, false);
  const out = cfg.mark ? E.cleanLocal(r.text, opts, true).text : again.text;
  return { text: out, hits: r.hits, left: unresolvedHits(again.hits) };
}

/**
 * Display-only version of an answer while it streams (Oh My Pi's text renderer): words the
 * tables know are shown fixed, other leaked text as "…". The stored answer is not touched;
 * the model rewrite replaces it when the reply is final.
 */
export function displayText(text, turn, cfg) {
  if (!turn || turn.skip || !text) return text;
  const opts = { ...engineOpts(turn, cfg), hide: true };
  const parts = E.splitCodeBlocks(text);
  if (parts.length % 2 === 1) {
    const last = parts[parts.length - 1];
    const nl = last.lastIndexOf("\n");
    const lastLine = last.slice(nl + 1);
    const sanitized = lastLine.replace(E.INLINE_CODE, (m) => " ".repeat(m.length));
    const stray = sanitized.indexOf("`");
    if (stray >= 0) {
      const cut = text.length - lastLine.length + stray;
      const prefix = text.slice(0, cut);
      const suffix = text.slice(cut);
      return (prefix ? E.cleanLocal(prefix, opts, true).text : "") + suffix;
    }
  }
  return E.cleanLocal(text, opts, true).text;
}

const OTHER_SCRIPT = /[^\x00-\u024F\u1E00-\u1EFF\u2000-\u2BFF\uFE00-\uFE0F\uFF00-\uFFEF]/;

/** Short rule added after tool output so progress notes stay in the answer language. */
export function toolReminder(turn, output, cfg) {
  if (!cfg.tool_reminder || !turn || turn.skip || !output || !String(output).trim()) return "";
  if (turn.target === "en" && !OTHER_SCRIPT.test(String(output))) return "";
  const req = E.requestedLanguages(turn.text || "");
  return E.guardFor(turn.target, new Set([turn.target, ...req]), false);
}

const LOG_MAX = 1_000_000;

/** Append artifact hit snippets (mirrors engine.core.write_log); rotates at 1 MB and never throws. */
export function writeArtifactLog(logPath, sessionId, path, hits) {
  if (!logPath || !hits || !hits.length) return;
  try {
    mkdirSync(dirname(logPath), { recursive: true });
    if (existsSync(logPath) && statSync(logPath).size > LOG_MAX) renameSync(logPath, `${logPath}.1`);
    const stamp = new Date().toISOString().replace("T", " ").slice(0, 19);
    const lines = hits.map(([kind, word, ctx]) => {
      const cleanCtx = String(ctx || "").replace(/[\n\t]/g, " ");
      return `${stamp}\t${sessionId || "default"}\t[${path || "artifact"}] ${kind}\t${word}\t${cleanCtx}\n`;
    });
    appendFileSync(logPath, lines.join(""), "utf8");
  } catch {
    /* never break the host on log failures */
  }
}

/** Check edited file payloads from a tool call; logs and optionally returns a non-forcing advisory. */
export function checkToolArtifacts(toolName, toolInput, turn, cfg, opts = {}) {
  const mode = cfg?.artifact_check || "off";
  if (mode === "off" || turn?.skip) return "";
  const edits = E.extractArtifactEdits(toolName, toolInput);
  if (!edits.length) return "";
  const allowed = turn ? E.requestedLanguages(turn.text || "") : new Set();
  const target = turn?.target || cfg?.default_language || "en";
  const advisories = [];
  for (const [path, newText, oldText] of edits) {
    const hits = E.checkArtifact(newText, { oldText, path, allowed });
    if (!hits.length) continue;
    debug("artifact", path || "<doc>", hits.map((h) => `${h[0]}:${h[1]}`).join(","));
    if (opts.logPath && (mode === "log" || cfg?.log || (mode === "warn" && opts.logOnly))) {
      writeArtifactLog(opts.logPath, opts.sessionId, path, hits);
    }
    if (mode === "warn" && !opts.logOnly) {
      const msg = E.artifactFeedback(hits, path, target);
      if (msg) advisories.push(msg);
    }
  }
  return advisories.join("\n\n");
}
