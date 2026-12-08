// pure-language engine, JavaScript edition (ES module, no dependencies).
//
// A line-for-line port of engine/core.py so OpenClaw, Pi and Oh My Pi plugins can
// run the same rules in process. Word tables and texts come from
// engine/data/tables.json (exported from the Python engine by
// tools/export_tables.py); tests/parity.py checks that both engines agree.
//
// Public API
//   detectLanguage(text) -> code | null
//   resolveTurn(memo, sessionKey, message, def = "en") -> { target, allowed, skip }
//   requestedLanguages(message) -> Set
//   guardFor(target, allowed, full = false) -> string
//   clean(text, opts) -> Promise<{ text, hits }>   (opts.rewriter may be async)
//   cleanLocal(text, opts) -> { text, hits }       (no model; final marks)
//   leaks(text, opts) -> hits
//   wrongLanguage(text, target, allowed) -> code | null
//   userTokens(message) -> { userWords, userCjk }
//   rewriteInstructions / rewriteMaxTokens / numberLines / parseRewrite / REWRITE_SCHEMA
//   checkArtifact(newText, opts) -> hits
//   extractArtifactEdits(toolName, toolInput) -> [[path, newText, oldText], ...]
//   artifactFeedback(hits, path, target) -> string

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const DATA = join(dirname(fileURLToPath(import.meta.url)), "..", "engine", "data");

function readJson(name, fallback) {
  try {
    return JSON.parse(readFileSync(join(DATA, name), "utf8"));
  } catch {
    return fallback;
  }
}

const T = readJson("tables.json", null);
if (!T) throw new Error("pure-language: engine/data/tables.json is missing");
const READ = readJson("hanja_ko.json", {});
let JA_HAN = new Set();
try {
  JA_HAN = new Set(readFileSync(join(DATA, "ja_kanji.txt"), "utf8"));
} catch {
  /* still works, just without the Japanese kanji table */
}

// ------------------------------------------------------------------ helpers
const set = (a) => new Set(a);
const g = (re) => new RegExp(re.source, re.flags.includes("g") ? re.flags : re.flags + "g");
const escapeRe = (s) => s.replace(/[.*+?^${}()|[\]\\\-#&~]/g, "\\$&").replace(/ /g, "\\ ");
const cpLen = (s) => [...s].length;
const isUpper = (s) => s === s.toUpperCase() && s !== s.toLowerCase();
const isLower = (s) => s === s.toLowerCase() && s !== s.toUpperCase();
const isAlpha = (c) => /\p{L}/u.test(c);
const findAll = (re, s) => [...s.matchAll(g(re))];
const WS = "\\s\\x1c-\\x1f\\x85";
const strip = (s) => s.replace(new RegExp(`^[${WS}]+|[${WS}]+$`, "g"), "");
const lstrip = (s) => s.replace(new RegExp(`^[${WS}]+`), "");
const rstrip = (s) => s.replace(new RegExp(`[${WS}]+$`), "");
const pySplitWs = (s) => strip(s).split(new RegExp(`[${WS}]+`)).filter(Boolean);
const head = (s, n) => [...s].slice(0, n).join("");

/** Python str.splitlines() */
export function splitlines(s) {
  if (!s) return [];
  const sep = /\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]/;
  const out = s.split(sep);
  if (out.length > 1 && out[out.length - 1] === "") out.pop();
  return out;
}

const pyCmp = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const sortedArr = (it) => [...it].sort(pyCmp);
const fmt = (tpl, vars) => tpl.replace(/\{(\w+)\}/g, (_, k) => vars[k]);
/** max(dict, key=dict.get): first key with the largest value, in insertion order */
function argmax(obj) {
  let best = null;
  for (const k of Object.keys(obj)) if (best === null || obj[k] > obj[best]) best = k;
  return best;
}

// ------------------------------------------------------------------ data
export const GUARD = T.GUARD;
const CJK_RE = /[\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+/;
const KANA_RE = /[\u3040-\u30FF]/;
const ZH_FUNC = set(T.ZH_FUNC);
const PUNCT_MAP = T.PUNCT_MAP;
const WORDS = T.WORDS;
const WORD_RE = new RegExp(
  Object.keys(WORDS).sort((a, b) => cpLen(b) - cpLen(a)).map(escapeRe).join("|"),
  "g",
);
// a period ends the word only at a sentence end ("legally."), not in "file.txt"
const LATIN_RE = /(?<![A-Za-z0-9_./\\:@#%=&?+~-])([A-Za-z]{2,})(?![A-Za-z0-9_/\\:@#%=&?+~-]|\.[A-Za-z0-9_])/g;
const LATIN_CONTRACTION_RE = /(?<![A-Za-z0-9_./\\:@#%=&?+~'-])([A-Za-z]{2,}(?:'[A-Za-z]+)?)(?![A-Za-z0-9_/\\:@#%=&?+~'-]|\.[A-Za-z0-9_])/g;
const HANGUL_CH = /[\uAC00-\uD7A3]/;
const LATIN_ALLOW = set(T.LATIN_ALLOW);
const PROPER_COLLIDE = set(T.PROPER_COLLIDE);
const LATIN_WORDS = T.LATIN_WORDS;
const LATIN_VERB_STEMS = set(T.LATIN_VERB_STEMS);
const LATIN_COMMON = set(T.LATIN_COMMON);
const PARTICLE_RE = /^(으로|이랑|이|가|은|는|을|를|과|와|로|랑)(?=$|[\s.,!?;:)\]"'~…·*_])/;
const PAIR = T.PAIR;
const VERBAL_RE = /^(는데|는지|는다|는|고|면|지만|니까|다|서|도록|려|며|겠|었|았|자|게|기)/;
const CAPS_PRED_RE = /^(?:하(?:다|고|며|면|지|게|니|는|여|였|겠|시|셔|셨|세|십|죠|네|군|더|려|도록|기(?=$|[\s.,!?;:)\]"'~…·*_]|에|는|가|를|도|만)|자(?=$|[\s.,!?;:)\]"'~…·*_]))|합(?:니다|니까|시다)|해(?:요|서|야|도|라|봐|주|줘|줄|졌|진|(?=$|[\s.,!?;:)\]"'~…·*_]))|했|한다|(?:한|할|함)(?=$|[\s.,!?;:)\]"'~…·*_])|되(?:다|고|며|면|지|게|니|는|어|었|겠|시|셔|셨|세|십|죠|네|군|더|려|도록|기(?=$|[\s.,!?;:)\]"'~…·*_]|에|는|가|를|도|만))|됩(?:니다|니까|시다)|돼(?:요|서|야|도|라|(?=$|[\s.,!?;:)\]"'~…·*_]))|됐|된다|(?:된|될|됨)(?=$|[\s.,!?;:)\]"'~…·*_])|적(?:인|입|이|으로|임|일|(?=$|[\s.,!?;:)\]"'~…·*_]))|스럽|스러(?:워|운|우|웠|울|움)|스런|는데|는지|는다)/;

export const INLINE_CODE = /``(?:[^`\n]|`(?!\x60)){1,200}``|`[^`\n]+`/g;
const FENCE_OPEN_RE = /^[ \t]*(`{3,}|~{3,})([^\r\n]*)$/;
const FENCE_CLOSE_RE = /^[ \t]*(`{3,}|~{3,})[ \t]*$/;
const INDENT_CODE_RE = /^(?: {4}|\t)(?![ \t]*(?:[-*+>][ \t]|\d+[.)][ \t]))/;
const BLOCK_CODE_RE = new RegExp(
  "(^[ \\t]*(?:```|~~~)[^\\r\\n]*\\r?\\n.*?^[ \\t]*(?:```|~~~)[ \\t]*\\r?$" +
    "|^[ \\t]*(?:```|~~~)[\\s\\S]*(?![\\s\\S])" +
    "|(?:^(?: {4}|\\t)(?![ \\t]*(?:[-*+>][ \\t]|\\d+[.)][ \\t]))[^\\n]*\\n?)+)",
  "gsm",
);
export const CODE_RE = new RegExp(
  "(^[ \\t]*(?:```|~~~)[^\\r\\n]*\\r?\\n.*?^[ \\t]*(?:```|~~~)[ \\t]*\\r?$" +
    "|^[ \\t]*(?:```|~~~)[\\s\\S]*(?![\\s\\S])" +
    "|(?:^(?: {4}|\\t)(?![ \\t]*(?:[-*+>][ \\t]|\\d+[.)][ \\t]))[^\\n]*\\n?)+" +
    "|``(?:[^`\\n]|`(?!\\x60)){1,200}``|`[^`\\n]+`)",
  "gsm",
);

/** Split markdown ``text`` into alternating ``[prose, code, prose, ...]`` chunks. */
export function splitCodeBlocks(text) {
  if (!text) return [""];
  const parts = [""];
  let fence = null;
  let inIndent = false;
  for (const raw of text.match(/[^\n]*\n|[^\n]+/g) || []) {
    let line = raw.endsWith("\n") ? raw.slice(0, -1) : raw;
    if (line.endsWith("\r")) line = line.slice(0, -1);
    if (fence !== null) {
      parts[parts.length - 1] += raw;
      const m = FENCE_CLOSE_RE.exec(line);
      if (m && m[1][0] === fence[0] && m[1].length >= fence[1]) {
        fence = null;
        parts.push("");
      }
      continue;
    }
    const m = FENCE_OPEN_RE.exec(line);
    if (m && (m[1][0] === "~" || !m[2].includes("`"))) {
      if (inIndent) {
        parts[parts.length - 1] += raw;
        inIndent = false;
      } else {
        parts.push(raw);
      }
      fence = [m[1][0], m[1].length];
    } else if (INDENT_CODE_RE.test(line)) {
      if (inIndent) parts[parts.length - 1] += raw;
      else {
        parts.push(raw);
        inIndent = true;
      }
    } else if (inIndent) {
      inIndent = false;
      parts.push(raw);
    } else {
      parts[parts.length - 1] += raw;
    }
  }
  return parts;
}

function stripCode(text) {
  const parts = splitCodeBlocks(text || "");
  return parts.filter((_, i) => i % 2 === 0).join(" ").replace(INLINE_CODE, " ");
}

// Pasted terminal / log material
const TERM_PROMPT_RE = new RegExp(
  "^\\s*(?:PS\\s+[A-Za-z]:[\\\\/][^>\\n]*>" +
    "|[A-Za-z]:[\\\\/][^>\\n<|\"]*>(?!>)" +
    "|(?:\\d+:\\s*)?[a-z]{1,3}d>" +
    "|\\d+:\\d+>" +
    "|>>>?(?:\\s|$)|\\.\\.\\.\\s" +
    "|[\\w.-]+@[\\w.-]+(?::[^\\n$#]*)?[$#%](?:\\s|$)" +
    "|[$%]\\s+\\S)",
);
const TERM_MISC_RE = new RegExp(
  "\\x1b\\[|\\[\\d{1,3}(?:;\\d{1,3})*m|" +
    "^\\s*Traceback \\(most recent call last\\)|^\\s*File \"[^\"]+\", line \\d+|" +
    "^\\s*at [\\w.$<>]+\\(.*\\)\\s*$|^\\s*[\\w.]+(?:Error|Exception|Warning)(?::|$)|" +
    "^\\s*\\[?\\d{4}-\\d\\d-\\d\\d[ T]\\d\\d:\\d\\d|^\\s*\\d\\d:\\d\\d:\\d\\d[.,]\\d+|" +
    "^\\s*(?:ERR|ERROR|WARN|WARNING|INFO|DEBUG|FATAL)[\\]:\\s]|" +
    "^\\s*[+-]{3} [ab]/|^@@ ",
);

/** True for a pasted terminal, log or stack-trace line (never prose to fix). */
export function isTechnical(line) {
  if (!line || !strip(line)) return false;
  if (TERM_PROMPT_RE.test(line) || TERM_MISC_RE.test(line)) return true;
  const body = strip(line);
  if (/[\uAC00-\uD7A3\u3040-\u30FF\u4E00-\u9FFF]/.test(body) || cpLen(body) < 12) return false;
  const sym = findAll(/[\\/|<>{}[\]=$*;:_@#%^~`"'()0-9.-]/, body).length;
  return sym * 10 >= cpLen(body.replace(/ /g, "")) * 4;
}

const NON_LATIN_LETTER = /[\u0370-\u1FFF\u3040-\u30FF\u3400-\u9FFF\uAC00-\uD7A3]/;

/** Indexes of terminal / log lines; a prompt line starts an output block. */
export function technicalLines(lines) {
  const tech = new Set();
  let block = false;
  lines.forEach((line, i) => {
    if (TERM_PROMPT_RE.test(line || "")) {
      block = true;
      tech.add(i);
      return;
    }
    if (block && strip(line) && (NON_LATIN_LETTER.test(line) || rstrip(line).endsWith("?"))) block = false;
    if (block || isTechnical(line)) tech.add(i);
  });
  return tech;
}

export function stripTechnical(text) {
  const lines = splitlines(text || "");
  const tech = technicalLines(lines);
  return lines.filter((_, i) => !tech.has(i)).join("\n");
}

const HANGUL_RUN = /[\uAC00-\uD7A3\u1100-\u11FF\u3130-\u318F]+/;
const KANA_RUN = /[\u3040-\u30FF\u31F0-\u31FF]+/;
const HAN_RUN = /[\u3400-\u4DBF\u4E00-\u9FFF\uF900-\uFAFF]+/;

// ------------------------------------------------------------ language table
const LANGS = T.LANGS;
export const LANG_NAMES = Object.fromEntries(Object.entries(LANGS).map(([k, v]) => [k, v[0]]));
const KO_NAMES = Object.fromEntries(Object.entries(LANGS).map(([k, v]) => [k, v[1]]));
const LANG_SCRIPT = Object.fromEntries(Object.entries(LANGS).map(([k, v]) => [k, v[3]]));
const STOP = Object.fromEntries(
  Object.entries(LANGS).filter(([, v]) => v[4]).map(([k, v]) => [k, set(pySplitWs(v[4]))]),
);
const ALIASES = Object.fromEntries(Object.entries(LANGS).map(([k, v]) => [k, [v[0], v[1], ...v[2]]]));
// codes people write for a language that are not its ISO 639-1 code
const CODE_ALIASES = {
  jp: "ja", kr: "ko", cn: "zh", iw: "he", in: "id", nb: "no", nn: "no",
  fil: "tl", kor: "ko", jpn: "ja", zho: "zh", chi: "zh", eng: "en",
};
const NAME_TO_CODE = new Map();
for (const [k, names] of Object.entries(ALIASES)) for (const n of names) NAME_TO_CODE.set(n.toLowerCase(), k);

/** A language setting as one of the table's codes: "ko-KR" and "ko_kr" → "ko", "korean"
 * and "한국어" → "ko", "jp" → "ja". Anything else is ``def``: an unknown code would make
 * every reply look like the wrong language. (Mirrors core.normalize_language.) */
export function normalizeLanguage(value, def = "en") {
  if (typeof value !== "string" || !value.trim()) return def;
  const v = value.trim().toLowerCase();
  if (Object.hasOwn(LANGS, v)) return v;
  if (Object.hasOwn(CODE_ALIASES, v)) return CODE_ALIASES[v];
  if (NAME_TO_CODE.has(v)) return NAME_TO_CODE.get(v);
  const head = v.split(/[-_]/, 1)[0];
  return head !== v ? normalizeLanguage(head, def) : def;
}
const SCRIPT_RANGES = T.SCRIPT_RANGES;
const SCRIPT_RE = Object.fromEntries(Object.entries(SCRIPT_RANGES).map(([s, r]) => [s, new RegExp(`[${r}]+`, "g")]));
const SCRIPT_DEFAULT = T.SCRIPT_DEFAULT;
const EN_DISTINCT = set(T.EN_DISTINCT);
const EN_COLLIDE = Object.fromEntries(Object.entries(T.EN_COLLIDE).map(([k, v]) => [k, set(v)]));

const ALIAS_TO_LANG = {};
for (const [l, al] of Object.entries(ALIASES)) for (const a of al) ALIAS_TO_LANG[a.toLowerCase()] = l;
const ALIAS_ALT = Object.keys(ALIAS_TO_LANG).sort((a, b) => cpLen(b) - cpLen(a)).map(escapeRe).join("|");

const FULL_CMD = [
  new RegExp(`(?<l>${ALIAS_ALT})\\s*(?:으로|로)\\s*(?:만\\s*)?(?:답|대답|답변|말|설명|대화|얘기|이야기|응답)`, "gi"),
  new RegExp(`(?:answer|respond|reply|speak|talk|explain|write (?:your|the) (?:answer|reply|response)s?)\\s+(?:only\\s+)?in\\s+(?<l>${ALIAS_ALT})`, "gi"),
  new RegExp(`(?:use|switch to)\\s+(?<l>${ALIAS_ALT})(?:\\s+(?:only|from now on|please))?\\s*[.!]?$`, "gim"),
  new RegExp(`(?<l>${ALIAS_ALT})\\s*で\\s*(?:答え|回答|返答|返事|説明|話|会話)`, "gi"),
  new RegExp(`(?:用|以|请用|請用)\\s*(?<l>${ALIAS_ALT})\\s*(?:回答|回复|回覆|答复|说明|說明|交流|对话|說|说)`, "gi"),
];
const PART_CMD = [
  new RegExp(
    `(?<l>${ALIAS_ALT})\\s*(?:으로|로)?\\s*[^\\n]{0,15}?(?:작성|써|쓰|번역|초안|만들|보내|준비|(?:표현|예시|문구|메일|원문|그대로)[^\\n]{0,12}?(?:알려|보여|써|쓰|작성|만들|넣어|포함|같이|함께|붙여|적어|줘|주세|부탁|추천|제시))`,
    "gi",
  ),
  new RegExp(`(?:translate|draft|write|compose|phrase)[^\\n]{0,40}?(?:in|into)\\s+(?<l>${ALIAS_ALT})`, "gi"),
  new RegExp(`(?<l>${ALIAS_ALT})\\s*(?:に翻訳|で書いて|の文面|に訳)`, "gi"),
  new RegExp(`(?:翻译成|翻譯成|译成|写成)\\s*(?<l>${ALIAS_ALT})`, "gi"),
];
const ALLOW_ALL_RE = /외국어 허용|allow foreign/i;
const URL_OR_PATH = /https?:\/\/\S+|\S+[\\/]\S+/g;
const VI_CHARS = /[ăâđêôơưạảấầẩẫậắằẳẵặẹẻẽếềểễệỉịọỏốồổỗộớờởỡợụủứừửữựỳỵỷỹ]/gi;

function stripNoise(msg) {
  msg = stripTechnical(stripCode(stripPastes(msg)));
  msg = msg.replace(URL_OR_PATH, " ");
  return splitlines(msg).filter((l) => !lstrip(l).startsWith(">")).join("\n");
}

const runLen = (re, text) => findAll(re, text).reduce((n, m) => n + m[0].length, 0);

function scriptCounts(text) {
  const c = {
    ko: findAll(/[\uAC00-\uD7A3]/, text).length,
    ja: findAll(/[\u3040-\u30FF]/, text).length,
    han: runLen(HAN_RUN, text),
    latin: findAll(/[A-Za-z\u00C0-\u024F\u1E00-\u1EFF]/, text).length,
    vi: findAll(VI_CHARS, text).length,
  };
  for (const [s, rx] of Object.entries(SCRIPT_RE)) c[s] = runLen(rx, text);
  return c;
}

function latinScores(text) {
  const words = findAll(/[a-z\u00E0-\u00FF\u0100-\u024F\u1E00-\u1EFF']+/, text.toLowerCase()).map((m) => m[0]);
  if (!words.length) return {};
  const ws = set(words);
  const scores = {};
  for (const [l, st] of Object.entries(STOP)) {
    if (LANG_SCRIPT[l] !== "latin") continue;
    let n = 0;
    for (const w of ws) if (st.has(w)) n++;
    scores[l] = n;
  }
  if (findAll(VI_CHARS, text).length >= 2) scores.vi = (scores.vi || 0) + 3;
  return scores;
}

function latinLang(text) {
  const scores = latinScores(text);
  if (!Object.keys(scores).length) return "en";
  const best = argmax(scores);
  return scores[best] ? best : "en";
}

function cyrillicInfo(text) {
  const t = text.toLowerCase();
  if (/[їєґ]/.test(t)) return ["uk", true, {}];
  if (/[әғқңұһ]/.test(t)) return ["kk", true, {}];
  if (/[ђћџљњј]/.test(t)) return ["sr", true, {}];
  const ws = set(findAll(/[\u0400-\u04FF]+/, t).map((m) => m[0]));
  const scores = {};
  for (const l of ["ru", "bg", "uk", "sr", "kk", "mn"]) {
    let n = 0;
    for (const w of ws) if (STOP[l].has(w)) n++;
    scores[l] = n;
  }
  if (/[өү]/.test(t)) return [scores.kk > scores.mn ? "kk" : "mn", true, scores];
  if (t.includes("і")) return [scores.kk > scores.uk ? "kk" : "uk", true, scores];
  const best = argmax(scores);
  return [scores[best] ? best : "ru", false, scores];
}

const cyrillicLang = (text) => cyrillicInfo(text)[0];

function arabicLang(text) {
  if (/[ٹڈڑںےۓ]/.test(text)) return "ur";
  if (/[پچژگکی]/.test(text)) return "fa";
  return "ar";
}

/** Best guess of the language a message is written in, or null if too short. */
export function detectLanguage(text) {
  const t = stripNoise(text || "");
  const c = scriptCounts(t);
  const others = Object.fromEntries(Object.keys(SCRIPT_RANGES).map((s) => [s, c[s]]));
  const top = argmax(others);
  if (c.ja >= 2 && c.ja * 3 >= c.han) return "ja";
  if (c.ko >= 2 && c.ko >= c.han && c.ko >= others[top]) return "ko";
  if (c.han >= 2 && c.han >= others[top]) return c.ja ? "ja" : "zh";
  if (others[top] >= 3 && others[top] * 2 >= Math.floor(c.latin / 3)) {
    if (top === "cyrillic") return cyrillicLang(t);
    if (top === "arabic") return arabicLang(t);
    if (top === "devanagari") {
      if (/(?<![\u0900-\u097FA-Za-z0-9_])(आहे|आणि|नाही)(?![\u0900-\u097FA-Za-z0-9_])/.test(t)) return "mr";
      if (/(छ|हुन्छ|गर्नु)/.test(t) && !/है/.test(t)) return "ne";
      return "hi";
    }
    return SCRIPT_DEFAULT[top];
  }
  if (c.latin >= 8) return latinLang(t);
  return null;
}

function codeLines(lines) {
  const out = new Set();
  let fence = null;
  lines.forEach((raw, i) => {
    const line = raw.endsWith("\r") ? raw.slice(0, -1) : raw;
    if (fence !== null) {
      out.add(i);
      const m = FENCE_CLOSE_RE.exec(line);
      if (m && m[1][0] === fence[0] && m[1].length >= fence[1]) fence = null;
      return;
    }
    const m = FENCE_OPEN_RE.exec(line);
    if (m && (m[1][0] === "~" || !m[2].includes("`"))) {
      out.add(i);
      fence = [m[1][0], m[1].length];
    } else if (INDENT_CODE_RE.test(line)) {
      out.add(i);
    }
  });
  return out;
}

function instructionLanguage(msg) {
  const raw = splitlines(msg || "").filter((l) => strip(l));
  const skip = technicalLines(raw);
  for (const i of pasteLines(raw)) skip.add(i);
  for (const i of codeLines(raw)) skip.add(i);
  const prose = raw.map((_, i) => i).filter((i) => !skip.has(i) && !lstrip(raw[i]).startsWith(">"));
  for (const idx of prose.slice(-3).reverse()) {
    const lang = detectLanguage(raw[idx]);
    if (lang) return [lang, [...raw.slice(0, idx), ...raw.slice(idx + 1)].join("\n")];
  }
  return [detectLanguage(msg), ""];
}

// "왜 영어로 대답했지?", "why did you answer in English?": talk about a past reply, not a request
const PAST_AFTER_RE = /^\s*(?:했|하였|한\s|한거|한 거|된|되었|하지\s*않|안\s*했)/;
// Korean requests: "영어로 대답해", "영어로 답해 줘", "영어로 말하라고", "영어로 답변 부탁해", "영어로만."
const KO_REQUEST_AFTER_RE = new RegExp(
  "^(?:변|하)?\\s*(?:을|를|은|는|도|만|좀)?\\s*" +
  "(?:해|하세요|하십시오|하시오|하라|해라|하자|합시다|할\\s*것|하도록|해야|하면|하기\\s*바|하길|" +
  "줘|주세요|주십시오|주시|주라|부탁|바랍|바래|요청|[.!]?\\s*$)");
const ASK_WHY_RE = /\b(?:why|did you|didn't you|have you|were you)\b|왜|어째서|なぜ|どうして|为什么|為什麼/i;
const PART_NEG_KO = /(?:지\s*말|지\s*마|지\s*않|(?<![\uAC00-\uD7A3])안\s*(?:써|쓰|해)|생략|제외|(?<![\uAC00-\uD7A3])빼[줘고서면]|없애|금지|(?<![\uAC00-\uD7A3])말고|섞여|섞이|끼어|들어갔|나왔|나와|나오)/;
const PART_PAST_RE = /^\s*(?:했|하였|되었|하지\s*않|안\s*했)/;
const PART_NEG_EN = /\b(?:don't|do not|never|avoid|without|stop|not)\s+$/i;

function findCmd(patterns, msg, commandsOnly = false, partial = false) {
  const found = [];
  msg = msg || "";
  for (const pat of patterns) {
    for (const m of msg.matchAll(pat)) {
      const lang = ALIAS_TO_LANG[m.groups.l.toLowerCase()];
      if (!lang) continue;
      if (commandsOnly || partial) {
        const end = m.index + m[0].length;
        const a = m.index ? msg.lastIndexOf("\n", m.index - 1) + 1 : 0;
        const nb = msg.indexOf("\n", end);
        const b = nb >= 0 ? nb : msg.length;
        const line = msg.slice(a, b);
        if (ASK_WHY_RE.test(line)) continue;
        // "영어로 대답하고", "영어로 답하는": a description, not a request
        if (commandsOnly && (PAST_AFTER_RE.test(msg.slice(end)) || (pat === patterns[0] && !KO_REQUEST_AFTER_RE.test(msg.slice(end))))) continue;
        if (partial) {
          if (PART_PAST_RE.test(msg.slice(end))) continue;
          if (pat === patterns[0] && PART_NEG_KO.test(msg.slice(m.index, Math.min(b, end + 20)))) continue;
          if (pat === patterns[1] && PART_NEG_EN.test(msg.slice(Math.max(a, m.index - 20), m.index))) continue;
        }
      }
      found.push([m.index, lang]);
    }
  }
  found.sort((a, b) => a[0] - b[0] || pyCmp(a[1], b[1]));
  return found.map((f) => f[1]);
}

const GUARD_PREFIXES = [...new Set([
  ...Object.values(T.GUARDS), ...Object.values(T.GUARDS_SHORT), T.GUARD_GENERIC, T.GUARD_SHORT_GENERIC,
].filter((t) => t.slice(0, 40).includes("]")).map((t) => t.slice(0, t.indexOf("]") + 1)).concat(["[pure-language]"]))];
// notices the host appends to the user's message ("[System: The skills ... changed ...]")
// up to 40 lines, each scanned with [^\n] only: linear, same as the Python engine
const HOST_NOTE_RE = /^[ \t]*\[(?:System|SYSTEM|IMPORTANT|Note|NOTE|Context|CONTEXT)\b(?:[^\n]*\n){0,40}?[^\r\n]*\][ \t]*\r?$/gm;
// the whole message is the host's (background job finished, nudges)
const HOST_TURN_RE = /^\s*\[(?:System|SYSTEM|IMPORTANT)\s*:/;
// one-line wrapper tags ("[OUT-OF-BAND USER MESSAGE — ...]", "[/OUT-OF-BAND USER MESSAGE]")
// words and separators never overlap and the tail is capped: linear
const HOST_TAG_RE = /^[ \t]*\[\/?[A-Z][A-Z0-9]*(?:[ _-][A-Z0-9]+)+\b[^\]\r\n]{0,200}\][ \t]*\r?$/gm;
// Hermes appends attached files and their warnings below the typed text, up to the end
const HOST_FOOTER_RE = /^--- (?:Context Warnings|Attached Context) ---[ \t]*\r?$/m;
// Hermes gateways put channel history above the user's message (Discord reply context and
// recent channel messages, Slack threads) and start the message itself with this line.
// The history holds the bot's own notices and other people's messages: not the user's words.
const HOST_CHANNEL_RE = /^\[New message\][ \t]*\r?\n/m;
// Claude Code delivers a finished background command as a turn of its own
// ("<task-notification><task-id>…</task-id>…<summary>Background command … completed</summary>…").
// One lazy scan per opening tag, to the closing tag or the end: linear, same as Python.
const HOST_XML_RE = /<task-notification>[\s\S]*?(?:<\/task-notification>|$(?![\s\S]))/g;
// Orca (an agent workspace app) types its own notice into the terminal as a prompt:
// "You have 1 orchestration message. Run `orca orchestration check --run … --terminal …`."
// English and alone in the message, it set the answer language to English mid-session.
const HOST_ORCA_RE = /^[ \t]*You have \d+ orchestration messages?\. Run `orca orchestration [^`\r\n]{0,300}`\.?[ \t]*\r?$/gm;
// Claude Code wraps pasted text: '<pasted_content id="7bf9">' … '</pasted_content id="7bf9">'.
// Pasted material, like "> " quotes: its languages are allowed, but it does not decide the answer language.
const PASTE_OPEN_RE = /<pasted_content\b[^<>\n]{0,100}>/;
const PASTE_CLOSE_RE = /<\/pasted_content\b[^<>\n]{0,100}>/;

/** Indexes of the lines inside pasted blocks, tags included (an unclosed paste runs to the end). */
function pasteLines(lines) {
  const out = new Set();
  let inside = false;
  lines.forEach((line, i) => {
    if (!inside && PASTE_OPEN_RE.test(line)) inside = true;
    if (inside) {
      out.add(i);
      if (PASTE_CLOSE_RE.test(line)) inside = false;
    }
  });
  return out;
}

function stripPastes(msg) {
  const lines = splitlines(msg);
  const pasted = pasteLines(lines);
  return pasted.size ? lines.filter((_, i) => !pasted.has(i)).join("\n") : msg;
}

/** The channel history a gateway put above the user's message ("" when there is none). */
export function channelContext(msg) {
  const m = HOST_CHANNEL_RE.exec(msg || "");
  return m ? msg.slice(0, m.index) : "";
}

/** The user's own words: drop host notices, channel history, attachments and this plugin's rule lines. */
export function stripHostNotes(msg) {
  msg = msg || "";
  const channel = HOST_CHANNEL_RE.exec(msg);
  if (channel) msg = msg.slice(channel.index + channel[0].length);
  msg = msg.replace(HOST_XML_RE, "").replace(HOST_ORCA_RE, "");
  if (!strip(msg) || HOST_TURN_RE.test(msg)) return "";
  const footer = HOST_FOOTER_RE.exec(msg);
  if (footer) msg = msg.slice(0, footer.index);
  msg = msg.replace(HOST_NOTE_RE, "").replace(HOST_TAG_RE, "");
  return strip(splitlines(msg).filter((l) => !GUARD_PREFIXES.some((p) => lstrip(l).startsWith(p))).join("\n"));
}

function userProse(msg) {
  return stripNoise(stripHostNotes(msg));
}

/** Languages the user explicitly asked to appear (only these are announced). */
export function requestedLanguages(msg) {
  return set(findCmd(PART_CMD, userProse(msg), false, true));
}

/** The rule text injected before the answer; ``full`` after a leak. */
export function guardFor(target, allowed, full = false) {
  const name = LANG_NAMES[target] ?? target;
  let base = full
    ? T.GUARDS[target] || fmt(T.GUARD_GENERIC, { name })
    : T.GUARDS_SHORT[target] || fmt(T.GUARD_SHORT_GENERIC, { name });
  const extra = sortedArr([...allowed].filter((l) => l !== target));
  if (extra.length) {
    const names = extra.map((l) => (target === "ko" ? KO_NAMES[l] ?? l : LANG_NAMES[l] ?? l)).join(", ");
    const notes = full ? T.ALLOW_NOTE : T.ALLOW_SHORT;
    base += fmt(notes[target] ?? (full ? T.ALLOW_NOTE.en : " Allowed: {names}."), { names });
  }
  return base;
}

// ------------------------------------------------- non-Korean target scanning
const spansOf = (re, line) => findAll(re, line).map((m) => [m.index, m.index + m[0].length]);

function scanForeign(line, target, allowed, exempt, userText, res, final, scriptsOnly = false, hide = false) {
  const ok = set([...allowed].map((l) => LANG_SCRIPT[l] ?? "latin"));
  ok.add(LANG_SCRIPT[target] ?? "latin");
  let spans = [];
  if (!scriptsOnly) {
    if (!ok.has("hangul")) spans.push(...spansOf(HANGUL_RUN, line));
    if (!ok.has("ja")) spans.push(...spansOf(KANA_RUN, line));
    if (!ok.has("ja") && !ok.has("han")) spans.push(...spansOf(HAN_RUN, line));
    else if (ok.has("ja") && !ok.has("han") && JA_HAN.size) {
      for (const m of findAll(HAN_RUN, line)) {
        for (let k = 0; k < m[0].length; k++) {
          if (!JA_HAN.has(m[0][k])) spans.push([m.index + k, m.index + k + 1]);
        }
      }
    }
  }
  for (const [s, rx] of Object.entries(SCRIPT_RE)) if (!ok.has(s)) spans.push(...spansOf(rx, line));
  if (!scriptsOnly) {
    if (!ok.has("latin")) {
      for (const m of line.matchAll(LATIN_RE)) {
        const w = m[1];
        const low = w.toLowerCase();
        if (isUpper(w) || isUpper(w[0]) || LATIN_ALLOW.has(low) || exempt.has(low)) continue;
        if (LATIN_COMMON.has(low)) spans.push([m.index, m.index + m[0].length]);
      }
    } else if (target !== "en" && !allowed.has("en") && LANG_SCRIPT[target] === "latin") {
      const stop = STOP[target] || new Set();
      const coll = EN_COLLIDE[target] || new Set();
      for (const m of line.matchAll(LATIN_CONTRACTION_RE)) {
        const w = m[1];
        const low = w.toLowerCase();
        if (EN_DISTINCT.has(low) && !stop.has(low) && !coll.has(low) && !exempt.has(low) &&
            (isLower(w) || isLower(w.slice(1)))) spans.push([m.index, m.index + m[0].length]);
      }
    }
  }
  spans = spans.filter(([a, b]) => !userText.includes(line.slice(a, b)));
  if (!spans.length) return line;
  spans.sort((x, y) => x[0] - y[0] || x[1] - y[1]);
  for (const [a, b] of spans) {
    res.hits.push([`${target}-${final ? "mark" : "rewrite"}`, line.slice(a, b), line.slice(Math.max(0, a - 20), b + 20)]);
  }
  if (!final) {
    res.unresolved = true;
    return line;
  }
  const out = [];
  let pos = 0;
  for (const [a, b] of spans) {
    if (a < pos) continue;
    if (hide) out.push(line.slice(pos, a), "…");
    else out.push(line.slice(pos, b), MK);
    pos = b;
  }
  out.push(line.slice(pos));
  return out.join("");
}

// ------------------------------------------------------------- Korean helpers
const isSyl = (ch) => !!ch && ch >= "\uAC00" && ch <= "\uD7A3";
const jong = (ch) => (isSyl(ch) ? (ch.charCodeAt(0) - 0xac00) % 28 : 0);
const compose = (cho, jung, jg) => String.fromCharCode(0xac00 + (cho * 21 + jung) * 28 + jg);
function splitSyl(ch) {
  const i = ch.charCodeAt(0) - 0xac00;
  return [Math.floor(i / 588), Math.floor((i % 588) / 28), i % 28];
}
const Y_VOWELS = new Set([2, 6, 7, 12, 17, 20]);

function initialRule(syl) {
  if (!isSyl(syl)) return syl;
  const [cho, jung, jg] = splitSyl(syl);
  if (cho === 5) return compose(Y_VOWELS.has(jung) ? 11 : 2, jung, jg);
  if (cho === 2 && Y_VOWELS.has(jung)) return compose(11, jung, jg);
  return syl;
}

function medialRule(prev, syl) {
  if ((syl === "렬" || syl === "률") && prev && [0, 4].includes(jong(prev))) return syl === "렬" ? "열" : "율";
  return syl;
}

function readHanja(run) {
  const res = [];
  const chars = [...run];
  for (let i = 0; i < chars.length; i++) {
    let r = READ[chars[i]];
    if (!r) return null;
    r = i === 0 ? initialRule(r) : medialRule(res[res.length - 1], r);
    res.push(r);
  }
  return res.join("");
}

function fixParticle(repl, rest) {
  const m = PARTICLE_RE.exec(rest);
  if (!m || !repl) return [rest, 0];
  const cur = m[1];
  const [withB, withoutB] = PAIR[cur];
  const j = jong(repl[repl.length - 1]);
  let want = j ? withB : withoutB;
  if ((cur === "으로" || cur === "로") && j === 8) want = "로";
  return [want, cur.length];
}

// ------------------------------------------------------------------ cleaning
const newLine = () => ({ text: "", hits: [], unresolved: false });
const hasZh = (s) => [...s].some((c) => ZH_FUNC.has(c));

function cleanCjk(seg, userCjk, res, final, hide = false, convertPunct = true) {
  if (convertPunct) for (const [src, dst] of Object.entries(PUNCT_MAP)) if (seg.includes(src)) seg = seg.split(src).join(dst);
  if (!CJK_RE.test(seg)) return seg;
  const out = [];
  let pos = 0;
  for (const m of findAll(CJK_RE, seg)) {
    const start = m.index;
    if (start < pos) continue;
    const run = m[0];
    out.push(seg.slice(pos, start));
    pos = start + run.length;
    if (userCjk.has(run)) {
      out.push(run);
      continue;
    }
    const ctx = seg.slice(Math.max(0, start - 20), pos + 20);
    const parts = [];
    let last = 0;
    for (const w of run.matchAll(WORD_RE)) {
      res.hits.push(["cjk-word", w[0], ctx]);
      parts.push([run.slice(last, w.index), false]);
      parts.push([WORDS[w[0]], true]);
      last = w.index + w[0].length;
    }
    parts.push([run.slice(last), false]);
    let text = "";
    for (const [piece, done] of parts) {
      if (done || !piece) {
        text += piece;
        continue;
      }
      const needsRewrite = KANA_RE.test(piece) || hasZh(piece) || readHanja(piece) === null;
      if (needsRewrite && !final) {
        res.unresolved = true;
        res.hits.push(["cjk-rewrite", piece, ctx]);
        text += piece;
        continue;
      }
      const reading = readHanja(piece);
      if (reading && !KANA_RE.test(piece) && !hasZh(piece)) {
        res.hits.push(["cjk-read", piece, ctx]);
        text += reading;
      } else {
        res.hits.push(["cjk-mark", piece, ctx]);
        text += hide ? "…" : piece + MK;
      }
    }
    if (text && text[0] !== MK && isSyl(text[0])) {
      const prev = start ? seg[start - 1] : "";
      if (!HANGUL_CH.test(prev)) text = initialRule(text[0]) + text.slice(1);
    }
    out.push(text);
    if (!hide || !text.endsWith("…")) {
      const [ptxt, used] = fixParticle(text, seg.slice(pos));
      if (used) {
        out.push(ptxt);
        pos += used;
      }
    }
  }
  out.push(seg.slice(pos));
  return out.join("");
}

const PHRASE_RE = /(?<![A-Za-z0-9_./\\:@#%=&?+~`-])[a-z]{2,}(?:[ -][a-z]{2,})+(?![A-Za-z0-9_/\\:@#%=&?+~`-]|\.[A-Za-z0-9_])/g;
const PHRASE_ALLOW = set(T.PHRASE_ALLOW);

function englishPhrases(seg, exempt) {
  const found = [];
  for (const m of seg.matchAll(PHRASE_RE)) {
    const words = m[0].split(/[ -]/);
    if (LATIN_ALLOW.has(words[0]) || words.every((w) => exempt.has(w))) continue;
    if (PHRASE_ALLOW.has(m[0])) continue;
    if (!HANGUL_CH.test(seg.slice(Math.max(0, m.index - 30), m.index + m[0].length + 30))) continue;
    found.push(m);
  }
  return found;
}

const PROSE_SUFFIX = /(?:ly|tion|sion|ment|ness|ive|ful|ous|able|ible|ity|ance|ence)$/;

function cleanLatin(seg, exempt, res, final, gluedOnly = false, hide = false) {
  const phrases = gluedOnly ? [] : englishPhrases(seg, exempt);
  const phraseSpans = [];
  if (phrases.length) {
    for (const m of phrases) {
      res.hits.push([`en-phrase-${final ? "mark" : "rewrite"}`, m[0], seg.slice(Math.max(0, m.index - 20), m.index + m[0].length + 20)]);
    }
    if (!final) {
      res.unresolved = true;
      for (const m of phrases) phraseSpans.push([m.index, m.index + m[0].length]);
    } else if (hide) {
      const out = [];
      let pos = 0;
      for (const m of phrases) {
        out.push(seg.slice(pos, m.index), "…");
        pos = m.index + m[0].length;
      }
      out.push(seg.slice(pos));
      seg = out.join("");
    } else {
      const out = [];
      let pos = 0;
      phrases.forEach((m, k) => {
        const end = m.index + m[0].length;
        out.push(seg.slice(pos, end), MK);
        pos = end;
        phraseSpans.push([m.index + k, end + k]);
      });
      out.push(seg.slice(pos));
      seg = out.join("");
    }
  }
  const out = [];
  let pos = 0;
  for (const m of seg.matchAll(LATIN_RE)) {
    const start = m.index;
    const end = start + m[0].length;
    if (start < pos) continue;
    if (phraseSpans.some(([pa, pb]) => pa <= start && end <= pb)) continue;
    const word = m[1];
    const low = word.toLowerCase();
    if (isUpper(word)) {
      if (word.length < 4 || LATIN_ALLOW.has(low) || exempt.has(low) || !CAPS_PRED_RE.test(seg.slice(end))) continue;
    } else if (isUpper(word[0])) {
      if (!isLower(word.slice(1)) || PROPER_COLLIDE.has(low) || !LATIN_COMMON.has(low)) continue;
    }
    if (LATIN_ALLOW.has(low) || exempt.has(low)) continue;
    const before = start ? seg[start - 1] : "";
    const after = end < seg.length ? seg[end] : "";
    const glued = HANGUL_CH.test(before) || HANGUL_CH.test(after);
    if (gluedOnly && !glued) continue;
    if (!glued && !LATIN_COMMON.has(low)) {
      if (!(isLower(word) && word.length >= 5 && PROSE_SUFFIX.test(word) &&
            (HANGUL_CH.test(seg.slice(Math.max(0, start - 12), start)) || HANGUL_CH.test(seg.slice(end, end + 12))))) continue;
    }
    if (!HANGUL_CH.test(seg.slice(Math.max(0, start - 40), end + 40))) continue;
    const ctx = seg.slice(Math.max(0, start - 20), end + 20);
    out.push(seg.slice(pos, start));
    pos = end;
    if (Object.prototype.hasOwnProperty.call(LATIN_WORDS, low)) {
      const repl = LATIN_WORDS[low];
      res.hits.push(["en-fixed", word, ctx]);
      const rest = seg.slice(pos);
      const [ptxt, used] = fixParticle(repl, rest);
      if (used) {
        out.push(repl + ptxt);
        pos += used;
      } else if (!LATIN_VERB_STEMS.has(low) && VERBAL_RE.test(rest)) out.push(repl + "하");
      else out.push(repl);
    } else if (!final) {
      res.unresolved = true;
      res.hits.push(["en-rewrite", word, ctx]);
      out.push(word);
    } else {
      res.hits.push(["en-mark", word, ctx]);
      out.push(hide ? "…" : word + MK);
    }
  }
  out.push(seg.slice(pos));
  return out.join("");
}

const TARGET_CHARS = T.TARGET_CHARS;
const TECH_CH = /[\\/:._=<>|*[\]{}()'"$#@-]/;
const TRIM_CH = " \t\r,.;!?()\"'“”‘’「」";
const QUOTED_RE = /"([^"\n]+)"|(?<![A-Za-z])'([^'\n]+)'|“([^”\n]+)”|‘([^’\n]+)’|「([^」\n]+)」/g;
const VERBATIM_SEP_RE = /(?:^(?:[-*+>]|\d+[.)])\s+|,\s+|\(\s*|:\s+)/g;

function targetChars(target) {
  const script = LANG_SCRIPT[target] ?? "latin";
  return TARGET_CHARS[script] ?? SCRIPT_RANGES[script] ?? "";
}

function trimSpan(line, a, b) {
  while (a < b && TRIM_CH.includes(line[a])) a++;
  while (b > a && TRIM_CH.includes(line[b - 1])) b--;
  return [a, b];
}

function isVerbatimQuote(piece, context) {
  if (!piece || !context.includes(piece)) return false;
  const cjk = CJK_RE.test(piece) || HANGUL_RUN.test(piece);
  return (
    pySplitWs(piece).length >= 3 ||
    cpLen(piece) >= 16 ||
    (cjk && cpLen(piece) >= 10) ||
    (TECH_CH.test(piece) && cpLen(piece) >= 6)
  );
}

function verbatimSpans(line, target, context) {
  if (!context) return [];
  const chars = targetChars(target);
  if (!chars) return [];
  const spans = [];
  for (const m of line.matchAll(new RegExp(`[^${chars}\`\\n]+`, "g"))) {
    const ms = m.index;
    const me = ms + m[0].length;
    const [a, b] = trimSpan(line, ms, me);
    if (isVerbatimQuote(line.slice(a, b), context)) {
      spans.push([a, b]);
      continue;
    }
    let found = false;
    for (const q of line.slice(ms, me).matchAll(QUOTED_RE)) {
      const [qa, qb] = trimSpan(line, ms + q.index + 1, ms + q.index + q[0].length - 1);
      if (isVerbatimQuote(line.slice(qa, qb), context)) {
        spans.push([qa, qb]);
        found = true;
      }
    }
    if (found) continue;
    for (const segM of line.slice(a, b).matchAll(/[^|—–\n]+/g)) {
      const [sa, sb] = trimSpan(line, a + segM.index, a + segM.index + segM[0].length);
      if (isVerbatimQuote(line.slice(sa, sb), context)) {
        spans.push([sa, sb]);
        continue;
      }
      let k = 0;
      for (const sep of line.slice(sa, sb).matchAll(VERBATIM_SEP_RE)) {
        if (k++ >= 12) break;
        const [ta, tb] = trimSpan(line, sa + sep.index + sep[0].length, sb);
        if (isVerbatimQuote(line.slice(ta, tb), context)) {
          spans.push([ta, tb]);
          break;
        }
      }
    }
  }
  return spans;
}

// File paths, URLs and Hermes `MEDIA:` lines name real files: one changed character
// (専用 -> 전용, 【 -> [) points the link at a file that does not exist.
const PATH_RE = new RegExp(
  "(?<![A-Za-z0-9_])MEDIA:[^\\r\\n]*" +
  "|(?<![A-Za-z0-9_])(?:https?|file)://[^\\s<>`\"']+" +
  "|(?<![A-Za-z0-9_])[A-Za-z]:[\\\\/][^\\s<>`\"'|*?]*" +
  "|(?<![A-Za-z0-9_\\\\/])(?:\\\\\\\\|~[\\\\/]|\\.\\.?[\\\\/])[^\\s<>`\"'|*?]*" +
  "|(?<![A-Za-z0-9_\\uAC00-\\uD7A3/\\\\:.])/(?:[^\\s/<>`\"']+/)+[^\\s<>`\"']*",
  "g");
const PATH_TAIL = ".,;:!?";
const URL_PARTICLE_RE = /(?<=[A-Za-z0-9_-])(?:에서|으로|로|을|를|은|는|이|가|의|에|와|과|도|만)$/;
const MD_LINK_RE = /\[[^\]\n]+\]\(([^\s()]+(?:\([^\s()]*\)[^\s()]*)*)\)/g;

const countIn = (s, ch) => s.split(ch).length - 1;

export function pathSpans(line) {
  const out = [];
  for (const m of line.matchAll(PATH_RE)) {
    const a = m.index;
    let b = a + m[0].length;
    if (!line.startsWith("MEDIA:", a)) {
      while (b > a && (PATH_TAIL.includes(line[b - 1]) ||
             (line[b - 1] === ")" && countIn(line.slice(a, b), "(") < countIn(line.slice(a, b), ")")))) b--;
      if (line.startsWith("http://", a) || line.startsWith("https://", a) || line.startsWith("file://", a)) {
        const mKo = URL_PARTICLE_RE.exec(line.slice(a, b));
        if (mKo) b -= mKo[0].length;
      }
    }
    if (b - a >= 3) out.push([a, b]);
  }
  return out;
}

function mdLinkDests(line) {
  const out = [];
  for (const m of line.matchAll(MD_LINK_RE)) {
    if (/[/\\.#:]/.test(m[1])) {
      const destStart = m.index + m[0].length - 1 - m[1].length;
      out.push([destStart, destStart + m[1].length]);
    }
  }
  return out;
}

function mergeSpans(spans) {
  const out = [];
  for (const [a, b] of [...spans].sort((x, y) => x[0] - y[0] || x[1] - y[1])) {
    if (out.length && a < out[out.length - 1][1]) out[out.length - 1][1] = Math.max(out[out.length - 1][1], b);
    else out.push([a, b]);
  }
  return out;
}

function cleanLine(line, exempt, userCjk, final, kw) {
  const codes = findAll(INLINE_CODE, line).map((m) => [m.index, m.index + m[0].length]);
  const paths = pathSpans(line);
  const links = mdLinkDests(line);
  const spans = mergeSpans([...codes, ...verbatimSpans(line, kw.target, kw.context), ...paths, ...links]);
  if (!spans.length) return cleanLineRaw(line, exempt, userCjk, final, kw);
  const keep = [];
  const maskedParts = [];
  let pos = 0;
  spans.forEach(([a, b], k) => {
    // paths, links and inline code keep their length, so "is there Hangul within 40 characters" reads the line as before
    const keepLen =
      paths.some(([p, q]) => p < b && q > a) ||
      links.some(([p, q]) => p < b && q > a) ||
      codes.some(([p, q]) => p < b && q > a);
    const ph = String.fromCharCode(0xe100 + k).repeat(keepLen ? cpLen(line.slice(a, b)) : 1);
    maskedParts.push(line.slice(pos, a), ph);
    keep.push([ph, line.slice(a, b)]);
    pos = b;
  });
  maskedParts.push(line.slice(pos));
  const res = cleanLineRaw(maskedParts.join(""), exempt, userCjk, final, kw);
  keep.forEach(([ph, piece]) => {
    res.text = res.text.split(ph).join(piece);
  });
  return res;
}

const GLOSS_RE = /([\u3040-\u30FF\u3400-\u9FFF\uF900-\uFAFF]+)\(([\uAC00-\uD7A3][\uAC00-\uD7A3 ·]*)\)/g;

const fixGloss = (line, quoteOk, res = null) =>
  line.replace(GLOSS_RE, (m0, orig, gloss, offset) => {
    if (res) res.hits.push(["cjk-gloss", orig, line.slice(Math.max(0, offset - 20), offset + m0.length + 20)]);
    return quoteOk ? `${gloss}(\`${orig}\`)` : gloss;
  });

function glued(text, start, end) {
  const before = start ? text[start - 1] : "";
  const after = end < text.length ? text[end] : "";
  return HANGUL_CH.test(before) || HANGUL_CH.test(after);
}

function masked(text, rx, pick, fn) {
  const keep = [];
  const hidden = text.replace(g(rx), (m0, offset) => {
    if (pick(m0, offset)) return m0;
    keep.push(m0);
    return String.fromCharCode(0xf000 + keep.length - 1);
  });
  let out = fn(hidden);
  keep.forEach((piece, k) => {
    out = out.split(String.fromCharCode(0xf000 + k)).join(piece);
  });
  return out;
}

function cleanLineRaw(line, exempt, userCjk, final, kw) {
  const { target, allowed, userText, hide = false } = kw;
  const res = newLine();
  if (target !== "ko") {
    res.text = scanForeign(line, target, allowed, exempt, userText, res, final, false, hide);
    return res;
  }
  const cjkOk = allowed.has("ja") || allowed.has("zh");
  let t = fixGloss(line, cjkOk, res);
  if (!cjkOk) t = cleanCjk(t, userCjk, res, final, hide);
  else {
    const base = t;
    t = masked(base, CJK_RE, (m0, off) => glued(base, off, off + m0.length) || (!allowed.has("zh") && hasZh(m0)),
      (x) => cleanCjk(x, userCjk, res, final, hide, false));
  }
  t = cleanLatin(t, exempt, res, final, allowed.has("en"), hide);
  if (!res.unresolved || final) t = scanForeign(t, target, allowed, exempt, userText, res, final, true, hide);
  else scanForeign(t, target, allowed, exempt, userText, res, final, true, hide);
  res.text = t;
  return res;
}

export const MARK_OPEN = "\u27e6";   // ⟦ ⟧ around the leaked words of a second try
export const MARK_CLOSE = "\u27e7";

/** ``lines``: the lines being sent; ⟦marked⟧ words add the rule for the marks. */
export function rewriteInstructions(target, allowed, sample, lines = []) {
  const name = LANG_NAMES[target] ?? target;
  let text = `Each line mixes in words from other languages. Rewrite each line entirely in natural ${name}, translating every foreign word; same meaning. `;
  if (sample && !(target in LANG_NAMES)) text += `Target language = language of: ${head(sample, 120)}. `;
  const keepL = sortedArr([...allowed].filter((l) => l !== target));
  if (keepL.length) text += `Keep ${keepL.map((l) => LANG_NAMES[l] ?? l).join(", ")} text as is. `;
  if (lines.some((l) => l.includes(MARK_OPEN))) {
    text += `Words in ${MARK_OPEN}${MARK_CLOSE} are foreign: replace each with ${name} words of the same meaning (never just delete it) and drop the marks. `;
  }
  return text + "Keep markdown, numbers, `code`, URLs, paths, names, ACRONYMS. Same line count and order, no numbering.";
}

/** ``line`` with each of ``words`` wrapped in ⟦ ⟧ (longest first, one pass). */
export function markWords(line, words) {
  const ws = [...new Set(words)].sort((x, y) => cpLen(y) - cpLen(x) || (x < y ? -1 : x > y ? 1 : 0));
  const rx = new RegExp(ws.map((w) => w.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|"), "g");
  return line.replace(rx, (m) => MARK_OPEN + m + MARK_CLOSE);
}

export const rewriteMaxTokens = (lines) => 64 + lines.reduce((n, l) => n + cpLen(l), 0) * 2;

export const REWRITE_SCHEMA = {
  type: "object", additionalProperties: false, required: ["lines"],
  properties: { lines: { type: "array", items: { type: "string" } } },
};

export const numberLines = (lines) => lines.map((l, i) => `${i + 1}\t${l}`).join("\n");

export function parseRewrite(parsed, n) {
  if (!parsed || typeof parsed !== "object" || !Array.isArray(parsed.lines)) return null;
  const got = parsed.lines.map((x) => String(x).replace(/^\d+\t/, ""));
  return got.length === n ? got : null;
}

const PREFIX_RE = /^\s*(?:[-*+]|\d+[.)]|#{1,6}|>|\|)?\s*/;

function structureOk(orig, neu) {
  if (typeof neu !== "string" || !strip(neu)) return false;
  if (strip(neu).includes("\n")) return false;
  if (strip(PREFIX_RE.exec(orig)[0]) !== strip(PREFIX_RE.exec(neu)[0])) return false;
  if (orig.split("|").length !== neu.split("|").length) return false;
  if (findAll(INLINE_CODE, orig).some((m) => !neu.includes(m[0]))) return false;
  if (pathSpans(orig).some(([a, b]) => !neu.includes(orig.slice(a, b)))) return false;
  if (mdLinkDests(orig).some(([a, b]) => !neu.includes(`](${orig.slice(a, b)})`))) return false;
  return cpLen(neu) <= Math.max(40, cpLen(orig) * 3);
}

function proseIndexes(lines) {
  const stripped = lines.map((l) => (l.endsWith("\r") ? l.slice(0, -1) : l));
  const out = [];
  let fence = null;
  const tech = technicalLines(stripped);
  stripped.forEach((line, i) => {
    if (fence !== null) {
      const m = FENCE_CLOSE_RE.exec(line);
      if (m && m[1][0] === fence[0] && m[1].length >= fence[1]) fence = null;
      return;
    }
    const m = FENCE_OPEN_RE.exec(line);
    if (m && (m[1][0] === "~" || !m[2].includes("`"))) {
      fence = [m[1][0], m[1].length];
      return;
    }
    if (!tech.has(i)) out.push(i);
  });
  return out;
}

const letters = (text) => [...text].filter(isAlpha);

/** The language a whole answer is written in when it is not the target, else null. */
export function wrongLanguage(text, target, allowed = new Set(), minLetters = 40) {
  allowed = new Set(allowed);
  const lines = (text || "").split("\n");
  let prose = proseIndexes(lines)
    .map((i) => (lines[i].endsWith("\r") ? lines[i].slice(0, -1) : lines[i]).replace(INLINE_CODE, " "))
    .join("\n");
  prose = prose.replace(URL_OR_PATH, " ");
  const lets = letters(prose);
  if (lets.length < minLetters) return null;
  const lang = detectLanguage(prose);
  if (!lang || lang === target || allowed.has(lang)) return null;
  const sLang = LANG_SCRIPT[lang] ?? "latin";
  const sTarget = LANG_SCRIPT[target] ?? "latin";
  const need = minLetters < 30 ? 2 : 3;
  if (target === "ja" && lang === "zh") {
    return findAll(KANA_RE, prose).length * 100 >= lets.length * 5 ? null : "zh";
  }
  if (sLang !== sTarget) {
    const chars = targetChars(target);
    if (!chars) return null;
    const own = findAll(new RegExp(`[${chars}]`), prose).length;
    if (own * 100 >= lets.length * 15) return null;
    return lang;
  }
  if (sTarget === "latin") {
    const scores = latinScores(prose);
    return (scores[lang] || 0) >= need && (scores[lang] || 0) >= (scores[target] || 0) * 2 + 1 ? lang : null;
  }
  if (sTarget === "cyrillic") {
    const [, distinct, scores] = cyrillicInfo(prose);
    if (distinct) return lang;
    return (scores[lang] || 0) >= need && (scores[lang] || 0) >= (scores[target] || 0) * 2 + 1 ? lang : null;
  }
  if (sTarget === "arabic" || sTarget === "devanagari") {
    if (lang !== "ar" && lang !== "hi") return lang;
    return lets.length >= Math.max(60, minLetters) ? lang : null;
  }
  return null;
}

function wholeLines(lines, target, lang = "") {
  const own = new RegExp(`[${targetChars(target)}]`);
  const sameScript = LANG_SCRIPT[lang] === LANG_SCRIPT[target] || (target === "ja" && lang === "zh");
  return proseIndexes(lines).filter((i) => {
    const rawLine = lines[i].endsWith("\r") ? lines[i].slice(0, -1) : lines[i];
    const body = rawLine.replace(INLINE_CODE, " ");
    const lets = letters(body);
    if (!sameScript) return lets.filter((c) => !own.test(c)).length >= 3;
    if (target === "ja" && lang === "zh") return lets.length >= 3 && findAll(KANA_RE, body).length * 10 < lets.length;
    return lets.length >= 3;
  });
}

async function wholeRewrite(text, target, allowed, userText, rewriter, lang, hits, limit) {
  const lines = text.split("\n");
  const own = new RegExp(`[${targetChars(target)}]`);
  const sameScript = LANG_SCRIPT[lang] === LANG_SCRIPT[target] || (target === "ja" && lang === "zh");
  let idxs = wholeLines(lines, target, lang);
  if (!idxs.length) return text;
  const firstOrig = lines[idxs[0]].endsWith("\r") ? lines[idxs[0]].slice(0, -1) : lines[idxs[0]];
  hits.push([`whole-${rewriter ? "rewrite" : "mark"}`, lang, head(strip(firstOrig), 60)]);
  if (!rewriter) return text;
  idxs = idxs.slice(0, limit);
  const origBodies = idxs.map((i) => (lines[i].endsWith("\r") ? lines[i].slice(0, -1) : lines[i]));
  let got;
  try {
    got = (await rewriter(origBodies, target, allowed, userText)) || [];
  } catch (exc) {
    if (typeof process !== "undefined" && process.env?.PURE_LANGUAGE_DEBUG) {
      console.error("[pure-language] whole-answer rewrite failed:", exc);
    }
    return text;
  }
  idxs.forEach((i, k) => {
    const origBody = origBodies[k];
    const gl = got[k];
    if (!gl || !strip(gl) || !structureOk(origBody, gl)) return;
    let ok = false;
    if (!sameScript) ok = own.test(gl);
    else if (target === "ja" && lang === "zh") {
      ok = strip(gl) !== strip(origBody) && (KANA_RE.test(gl) || !wrongLanguage(gl, target, allowed, 12));
    } else {
      ok = strip(gl) !== strip(origBody) && !wrongLanguage(gl, target, allowed, 12);
    }
    if (ok) {
      const cr = lines[i].endsWith("\r") ? "\r" : "";
      hits.push(["rewritten", head(strip(origBody), 60), head(strip(gl), 60)]);
      lines[i] = gl + cr;
    }
  });
  return lines.join("\n");
}

function sentences(line) {
  const codes = findAll(INLINE_CODE, line).map((m) => [m.index, m.index + m[0].length]);
  const out = [];
  let start = 0;
  let ci = 0;
  const n = line.length;
  for (let k = 0; k < n; k++) {
    while (ci < codes.length && codes[ci][1] <= k) ci++;
    if (ci < codes.length && codes[ci][0] <= k && k < codes[ci][1]) continue;
    const ch = line[k];
    if (".!?".includes(ch) && k + 1 < n && line[k + 1] === " ") {
      let end = k + 1;
      while (end < n && line[end] === " ") end++;
      out.push([start, k + 1]);
      start = end;
    } else if ("。！？".includes(ch) && k + 1 < n && !"」』”）)]\"'".includes(line[k + 1])) {
      let end = k + 1;
      while (end < n && line[end] === " ") end++;
      out.push([start, k + 1]);
      start = end;
    }
  }
  if (start < n) out.push([start, n]);
  return out;
}

const REWRITE_CACHE = new Map();
const CACHE_MAX = 500;

/** Tests only. */
export function _clearRewriteCache() {
  REWRITE_CACHE.clear();
}

function cachePut(key, value) {
  if (!REWRITE_CACHE.has(key) && REWRITE_CACHE.size >= CACHE_MAX) REWRITE_CACHE.delete(REWRITE_CACHE.keys().next().value);
  REWRITE_CACHE.set(key, value);
}

function prepare(opts) {
  const target = opts.target ?? "ko";
  const allowedIn = opts.allowed ? [...opts.allowed] : [];
  const allowed = new Set(allowedIn.length ? allowedIn : [target]);
  const userText = opts.userText ?? "";
  return {
    target, allowed, userText,
    userWords: new Set(opts.userWords ?? []),
    userCjk: new Set(opts.userCjk ?? []),
    context: userText + "\n" + (opts.context ?? ""),
    maxLines: Math.max(1, Math.trunc(opts.maxLines ?? 20)),
    localFirst: Boolean(opts.localFirst),
    hide: Boolean(opts.hide),
  };
}

function firstPass(text, o, final, needs = (r) => r.unresolved) {
  const kw = { target: o.target, allowed: o.allowed, userText: o.userText, context: o.context, hide: o.hide };
  const parts = splitCodeBlocks(text);
  const codeTerms = new Set();
  for (let i = 1; i < parts.length; i += 2) {
    for (const m of findAll(/[A-Za-z]{2,}/, parts[i] ?? "")) codeTerms.add(m[0].toLowerCase());
  }
  for (let i = 0; i < parts.length; i += 2) {
    for (const ic of findAll(INLINE_CODE, parts[i] ?? "")) {
      for (const m of findAll(/[A-Za-z]{2,}/, ic[0])) codeTerms.add(m[0].toLowerCase());
    }
  }
  const exempt = new Set([...o.userWords, ...codeTerms]);
  const hits = [];
  const pending = [];
  const splitParts = new Map();
  for (let i = 0; i < parts.length; i += 2) {
    const lines = parts[i].split("\n");
    const bodies = lines.map((l) => (l.endsWith("\r") ? l.slice(0, -1) : l));
    const tech = technicalLines(bodies);
    lines.forEach((line, j) => {
      if (tech.has(j)) return;
      const cr = line.endsWith("\r") ? "\r" : "";
      const body = cr ? line.slice(0, -1) : line;
      const r = cleanLine(body, exempt, o.userCjk, final, kw);
      hits.push(...r.hits);
      if (needs(r, body)) pending.push([i, j, body, cr]);
      lines[j] = r.text + cr;
    });
    splitParts.set(i, lines);
  }
  return { kw, parts, exempt, hits, pending, splitParts };
}

const join_ = (st) => {
  for (const [i, lines] of st.splitParts) st.parts[i] = lines.join("\n");
  return st.parts.join("");
};

/** Full cleaning. ``opts.rewriter(lines, target, allowed, sample)`` may be async. */
// private-use placeholder put after a leak that stays unfixed; turned into ⚠ or dropped
const MK = "\uE000";
const unmark = (text, mark) => text.split(MK).join(mark ? "⚠" : "");

export async function clean(text, opts = {}) {
  const rewrite = opts.rewrite ?? true;
  const rewriter = rewrite ? opts.rewriter ?? null : null;
  const o = prepare(opts);
  const lang = wrongLanguage(text, o.target, o.allowed);
  if (lang) {
    const hits = [];
    const out = await wholeRewrite(text, o.target, o.allowed, o.userText, rewriter, lang, hits, Math.max(60, o.maxLines));
    return { text: out, hits };
  }
  // With a rewriter every leaking line goes to the model; word tables and Hanja readings
  // can read awkwardly, so they are only the fallback (opts.localFirst restores rules first).
  const modelAll = Boolean(rewrite && rewriter && !o.localFirst);
  // A sentence wholly in another language inside an answer in the target: its words are
  // not leaks one by one (that is how quotes and names look), so it was never sent, and a
  // drifted sentence stayed as written. Material of this turn quoted word for word is left alone.
  const foreign = (s) => {
    s = strip(s);
    return Boolean(s) && !o.context.includes(s) && wrongLanguage(s, o.target, o.allowed, 12) !== null;
  };
  const foreignInLine = (s) => {
    if (foreign(s)) return true;
    if (cpLen(s) > 80 && !lstrip(s).startsWith("|")) {
      return sentences(s).some(([a, b]) => foreign(s.slice(a, b)));
    }
    return false;
  };
  const half = (g) => sentences(g).some(([a, b]) => foreign(g.slice(a, b)));
  const baseNeeds = modelAll ? (r) => r.unresolved || r.hits.some((h) => h[0] !== "cjk-gloss") : (r) => r.unresolved;
  const needs = modelAll ? (r, s = "") => baseNeeds(r) || foreignInLine(s) : (r) => baseNeeds(r);
  const st = firstPass(text, o, !rewrite, needs);
  const { kw, exempt, hits, pending, splitParts } = st;
  if (pending.length) {
    const allowedKey = sortedArr(o.allowed).join(",");
    const ck = (u) => `${o.target}\u0000${allowedKey}\u0000${u}`;
    const plans = pending.map(([, , orig]) => {
      const units = [];
      if (cpLen(orig) > 80 && !lstrip(orig).startsWith("|")) {
        for (const [a, b] of sentences(orig)) {
          if (needs(cleanLine(orig.slice(a, b), exempt, o.userCjk, false, kw), orig.slice(a, b))) units.push([a, b]);
        }
      }
      return units.length ? units : [[0, orig.length]];
    });
    let todo = [];
    pending.forEach(([, , orig], k) => {
      for (const [a, b] of plans[k]) todo.push(orig.slice(a, b));
    });
    todo = [...new Set(todo)].filter((u) => !REWRITE_CACHE.has(ck(u))).slice(0, o.maxLines);
    const debugFail = (what, exc) => {
      if (typeof process !== "undefined" && process.env?.PURE_LANGUAGE_DEBUG) console.error(`[pure-language] ${what}:`, exc);
    };
    let answered = Boolean(rewrite && rewriter); // the model answered: a second try may help
    let elapsed = 0;
    if (todo.length && answered) {
      let got = [];
      const started = Date.now();
      try {
        got = (await rewriter(todo, o.target, o.allowed, o.userText)) || [];
      } catch (exc) {
        debugFail("rewriter failed", exc);
      }
      elapsed = (Date.now() - started) / 1000;
      answered = got.length > 0;
      todo.forEach((u, k) => {
        if (k < got.length && structureOk(u, got[k])) cachePut(ck(u), got[k]);
      });
    }
    const accepted = (u, whole) => {
      let gl = REWRITE_CACHE.get(ck(u));
      gl = gl && strip(gl) ? (whole ? gl : strip(gl)) : null;
      if (gl !== null && gl !== u && !cleanLine(gl, exempt, o.userCjk, true, kw).hits.some((h) => h[0].endsWith("mark"))
          && !(modelAll && half(gl))) return gl;   // half translated: a sentence still another language
      return null;
    };
    // A small model often returns a short line unchanged; send those once more with the
    // leaked words marked. Only after a quick answer: the second call must fit the hook limit.
    if (answered && elapsed <= (opts.retryWithin ?? 3)) {
      const again = new Map();
      pending.forEach(([, , orig], k) => {
        for (const [a, b] of plans[k]) {
          const u = orig.slice(a, b);
          if (again.has(u) || accepted(u, a === 0 && b === orig.length) !== null) continue;
          let left = cleanLine(u, exempt, o.userCjk, true, kw).hits
            .filter((h) => h[0].endsWith("mark") && h[1] && u.includes(h[1])).map((h) => h[1]);
          if (modelAll && foreign(u)) left = [strip(u)]; // a sentence in another language: all of it
          if (left.length && !u.includes(MARK_OPEN) && !u.includes(MARK_CLOSE)) {
            const m = markWords(u, left);
            if (!REWRITE_CACHE.has(ck(m))) again.set(u, m); // tried before: do not ask again
          }
        }
      });
      const retry = [...again.entries()].slice(0, o.maxLines);
      if (retry.length) {
        let got = [];
        try {
          got = (await rewriter(retry.map((e) => e[1]), o.target, o.allowed, o.userText)) || [];
        } catch (exc) {
          debugFail("rewriter failed on the second try", exc);
        }
        retry.forEach(([u, m], k) => {
          const g = k < got.length ? got[k] : undefined;
          if (typeof g === "string") cachePut(ck(m), g);
          if (typeof g === "string" && !g.includes(MARK_OPEN) && !g.includes(MARK_CLOSE) && structureOk(u, g)) cachePut(ck(u), g);
        });
      }
    }
    pending.forEach(([i, j, orig, cr], k) => {
      const cand = [];
      let pos = 0;
      let used = 0;
      for (const [a, b] of plans[k]) {
        const gl = accepted(orig.slice(a, b), a === 0 && b === orig.length);
        cand.push(orig.slice(pos, a));
        if (gl !== null) {
          cand.push(gl);
          used++;
        } else cand.push(orig.slice(a, b));
        pos = b;
      }
      cand.push(orig.slice(pos));
      const fixed = cleanLine(cand.join(""), exempt, o.userCjk, true, kw);
      if (used) hits.push(["rewritten", head(strip(orig), 60), head(strip(fixed.text), 60)]);
      hits.push(...fixed.hits.filter((h) => h[0].endsWith("mark") || h[0].endsWith("read")));
      splitParts.get(i)[j] = fixed.text + cr;
    });
  }
  // what neither the model nor the rules could fix: left as written, or flagged with ⚠
  return { text: unmark(join_(st), opts.mark), hits };
}

/**
 * Synchronous local pass. ``final`` true: unfixable leaks are final (⚠ with
 * ``opts.mark``, same as clean() without a rewriter). ``final`` false: unfixable leaks are left as they
 * are and reported in ``unresolved`` (for hosts that ask the model to restate).
 */
export function cleanLocal(text, opts = {}, final = true) {
  const o = prepare(opts);
  const lang = wrongLanguage(text, o.target, o.allowed);
  if (lang) {
    const idxs = wholeLines(text.split("\n"), o.target, lang);
    return { text, hits: idxs.length ? [["whole-mark", lang, head(strip(text.split("\n")[idxs[0]]), 60)]] : [], unresolved: idxs.length > 0, whole: lang };
  }
  const st = firstPass(text, o, final);
  return { text: unmark(join_(st), opts.mark), hits: st.hits, unresolved: st.pending.length > 0, whole: null };
}

/** Sentences wholly in another language inside a reply in the target (not quoted from context). */
export function foreignSentenceHits(text, opts = {}) {
  const o = prepare(opts);
  if (wrongLanguage(text, o.target, o.allowed)) return [];
  const foreign = (s) => {
    s = strip(s);
    return Boolean(s) && !o.context.includes(s) && wrongLanguage(s, o.target, o.allowed, 12) !== null;
  };
  const hits = [];
  const parts = splitCodeBlocks(text || "");
  for (let i = 0; i < parts.length; i += 2) {
    const lines = parts[i].split("\n");
    const bodies = lines.map((l) => (l.endsWith("\r") ? l.slice(0, -1) : l));
    const tech = technicalLines(bodies);
    bodies.forEach((body, j) => {
      if (tech.has(j) || !strip(body)) return;
      if (foreign(body)) {
        hits.push(["foreign-rewrite", head(strip(body), 60), head(strip(body), 60)]);
      } else if (cpLen(body) > 80 && !lstrip(body).startsWith("|")) {
        for (const [a, b] of sentences(body)) {
          const sent = body.slice(a, b);
          if (foreign(sent)) hits.push(["foreign-rewrite", head(strip(sent), 60), head(strip(body), 60)]);
        }
      }
    });
  }
  return hits;
}

/** True when ``text`` contains a prose line or sentence wholly in another language. */
export function hasForeignSentence(text, opts = {}) {
  return foreignSentenceHits(text, opts).length > 0;
}

/** Hits for a finished answer without rewriting anything. */
export function leaks(text, opts = {}) {
  return cleanLocal(text, opts, true).hits.filter((h) => h[0] !== "rewritten");
}

/** Words of the user's message that may appear in the answer unchanged. */
export function userTokens(msg) {
  msg = msg || "";
  return {
    userWords: new Set(findAll(/[A-Za-z]{2,}/, msg).map((m) => m[0].toLowerCase())),
    userCjk: new Set([...findAll(CJK_RE, msg), ...findAll(HANGUL_RUN, msg)].map((m) => m[0])),
  };
}

/** Latin words (lowercase) of the user's own sentences: what stays allowed in later
 * turns. Pasted blocks, code blocks, terminal and log lines, quotes, URLs and paths are
 * left out; inline code stays. (Mirrors core.own_words.) */
export function ownWords(msg) {
  let text = splitCodeBlocks(stripPastes(msg || "")).filter((_, i) => i % 2 === 0).join(" ");
  text = stripTechnical(text).replace(URL_OR_PATH, " ");
  text = splitlines(text).filter((l) => !lstrip(l).startsWith(">")).join("\n");
  return [...new Set(findAll(/[A-Za-z]{2,}/, text).map((m) => m[0].toLowerCase()))];
}

const ONCE_RE = /이번(?:만|에는|엔)|이 질문(?:만|에는|은)|just (?:this|once)|this time|今回(?:だけ)?|这次|這次/i;

/** Decide { target, allowed, skip } for this turn; ``memo`` persists between turns. */
function shortLatin(text) {
  const words = (text || "").match(/[A-Za-z\u00C0-\u024F\u1E00-\u1EFF']+/g) || [];
  return words.length <= 3 && words.reduce((n, w) => n + w.length, 0) < 25;
}

export function resolveTurn(memo, sessionId, msg, def = "en") {
  const key = sessionId || "default";
  memo.sticky ??= {};
  memo.last ??= {};
  const sticky = memo.sticky;
  const last = memo.last;
  msg = stripHostNotes(msg);
  const prose = stripNoise(msg);
  const full = findCmd(FULL_CMD, prose, true);
  const once = full.length > 0 && ONCE_RE.test(prose);
  if (full.length && !once) sticky[key] = full[full.length - 1];
  const part = set(findCmd(PART_CMD, prose, false, true));
  let [inst, rest] = instructionLanguage(msg);
  // "continue", "ok", "go on": a short English word does not switch the language
  if (inst && inst !== (last[key] || def) && LANG_SCRIPT[inst] === "latin" && shortLatin(prose)) inst = null;
  const target = full.length ? full[full.length - 1] : sticky[key] || inst || last[key] || def;
  if (!once) last[key] = target;
  const allowed = new Set([target, ...part]);
  let t = stripTechnical(stripCode(rest));
  t = t.replace(URL_OR_PATH, " ");
  const c = scriptCounts(t);
  if (c.ko >= 6) allowed.add("ko");
  if (c.ja >= 3) allowed.add("ja");
  if (c.han >= 6 && !c.ja) allowed.add("zh");
  for (const s of Object.keys(SCRIPT_RANGES)) {
    if (c[s] >= 6) {
      const d = detectLanguage(t);
      allowed.add(LANG_SCRIPT[d || ""] === s ? d : SCRIPT_DEFAULT[s]);
    }
  }
  if (findAll(/[A-Za-z]{2,}/, t).length >= 8) allowed.add(latinLang(t));
  const skip = ALLOW_ALL_RE.test(msg);
  for (const d of [sticky, last]) {
    const keys = Object.keys(d);
    if (keys.length > 200) for (const k of keys.slice(0, -100)) delete d[k];
  }
  return { target, allowed, skip };
}

// ------------------------------------------------------------ artifact check
const HANGUL_SYL_RUN = /[\uAC00-\uD7A3]+/;
const LATIN_WORD_ART_RE = /[A-Za-z\u00C0-\u024F\u1E00-\u1EFF]{2,}/g;
const LATIN_CH_ART_RE = /[A-Za-z\u00C0-\u024F\u1E00-\u1EFF]/g;
const HAS_LETTER_RE = /[\p{L}]/u;
const PAREN_GLOSS_RE = /[(（]([^()（）\r\n]{1,60})[)）]/g;
const ART_QUOTE_RE = /"([^"\r\n]{1,80})"|(?<![A-Za-z0-9_])'([^'\r\n]{1,80})'(?![A-Za-z0-9_])|“([^”\r\n]{1,80})”|‘([^’\r\n]{1,80})’|「([^」\r\n]{1,80})」|『([^』\r\n]{1,80})』/g;
const ARROW_SEP_RE = /\s*(?:→|↔|<->|->|=>)\s*/;
const MD_SEP_ROW_RE = /^\|?[\s:|-]+\|?$/;
const SENT_BREAK_ART_RE = /(?:[.!?]\s|[。！？])/;
const HASH_PRAGMA_RE = /^#+\s*(?:-\*-|coding[:=]|noqa\b|type:\s|pragma:|pylint:|fmt:|isort:|ruff:)/i;
const CODE_SKIP_LINE_RE = /^\s*(?:import\b|from\s+\S+\s+import\b|export\s+.*\s+from\b|#include\b|using\b|package\b)|\b(?:re\.compile|new\s+RegExp)\s*\(/;
const TEMPLATE_INTERP_RE = /\$\{[^{}\r\n]*\}/g;

const LOCK_FILES = set([
  "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "cargo.lock", "uv.lock",
  "poetry.lock", "composer.lock", "gemfile.lock", "bun.lock", "bun.lockb",
]);
const DOC_EXTS = set([".md", ".markdown", ".mdx", ".txt", ".rst", ".adoc", ".org"]);
const CODE_C_EXTS = set([
  ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".rs", ".go", ".java", ".kt", ".kts",
  ".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".cs", ".swift", ".scala",
  ".css", ".scss", ".less", ".jsonc", ".dart", ".zig", ".v", ".groovy", ".gradle",
]);
const CODE_HASH_EXTS = set([
  ".py", ".pyi", ".ipynb", ".rb", ".sh", ".bash", ".zsh", ".ps1", ".psm1",
  ".yaml", ".yml", ".toml", ".r", ".pl", ".pm", ".fish", ".mk", ".cmake",
]);
const CODE_HASH_NAMES = set(["dockerfile", "makefile", "rakefile", "gemfile", "justfile"]);
const CODE_DASH_EXTS = set([".sql", ".lua", ".hs", ".elm", ".ada", ".vhdl"]);
const CODE_HTML_EXTS = set([".html", ".htm", ".xml", ".xhtml", ".vue", ".svelte"]);

const ART_IGNORE_TOOLS = set([
  "read", "read_file", "grep", "glob", "ls", "find", "bash", "shell", "terminal",
  "exec_command", "web_fetch", "search_web",
]);
const ART_EDIT_TOOLS = set([
  "write", "edit", "multiedit", "multi_edit", "notebookedit", "notebook_edit",
  "write_file", "edit_file", "create_file", "replace_file_content", "multi_replace_file_content",
  "apply_patch", "patch", "str_replace", "str_replace_editor", "insert_edit_into_file",
]);

function artifactMode(path) {
  const p = (path || "").trim().replace(/\\/g, "/");
  if (!p) return "doc";
  const base = p.split("/").pop().toLowerCase();
  if (base.endsWith(".min.js") || base.endsWith(".min.css") || base.endsWith(".min.mjs") ||
      base.endsWith(".map") || LOCK_FILES.has(base)) return null;
  const dot = base.lastIndexOf(".");
  const ext = dot >= 0 ? base.slice(dot) : "";
  if (DOC_EXTS.has(ext)) return "doc";
  if (CODE_C_EXTS.has(ext)) return "code-c";
  if (CODE_HASH_EXTS.has(ext) || CODE_HASH_NAMES.has(base)) return "code-hash";
  if (ext === ".php") return "code-php";
  if (CODE_DASH_EXTS.has(ext)) return "code-dash";
  if (CODE_HTML_EXTS.has(ext)) return "code-html";
  if (ext === ".json") return "code-json";
  return null;
}

function artifactNonLatinTokens(text) {
  const tokens = new Set();
  for (const m of findAll(HANGUL_SYL_RUN, text)) tokens.add(m[0]);
  for (const m of findAll(KANA_RUN, text)) tokens.add(m[0]);
  for (const m of findAll(HAN_RUN, text)) tokens.add(m[0]);
  for (const [s, rx] of Object.entries(SCRIPT_RE)) {
    for (const m of findAll(rx, text)) {
      if (s !== "greek" || cpLen(m[0]) >= 3) tokens.add(m[0]);
    }
  }
  return tokens;
}

function stripFrontmatter(text) {
  const lines = text.split("\n");
  if (!lines.length) return text;
  const first = lines[0].endsWith("\r") ? lines[0].slice(0, -1) : lines[0];
  if (first !== "---") return text;
  for (let i = 1; i < lines.length; i++) {
    const cur = lines[i].endsWith("\r") ? lines[i].slice(0, -1) : lines[i];
    if (cur === "---") return "\n".repeat(i + 1) + lines.slice(i + 1).join("\n");
  }
  return text;
}

function scanSegmentMixed(seg, allowed) {
  if (!seg || !strip(seg)) return [];
  const koRuns = findAll(HANGUL_SYL_RUN, seg);
  const kanaRuns = findAll(KANA_RUN, seg);
  const hanRuns = findAll(HAN_RUN, seg);
  const otherRuns = {};
  for (const [s, rx] of Object.entries(SCRIPT_RE)) {
    const ms = findAll(rx, seg).filter((m) => s !== "greek" || cpLen(m[0]) >= 3);
    if (ms.length) otherRuns[s] = ms;
  }
  const sumLen = (ms) => ms.reduce((n, m) => n + m[0].length, 0);
  const koN = sumLen(koRuns);
  const kanaN = sumLen(kanaRuns);
  const hanN = sumLen(hanRuns);
  const otherN = Object.fromEntries(Object.keys(SCRIPT_RANGES).map((s) => [s, sumLen(otherRuns[s] || [])]));
  const topOther = argmax(otherN);
  const topOtherN = otherN[topOther];
  const latinCnt = findAll(LATIN_CH_ART_RE, seg).length;
  const latinWords = findAll(LATIN_WORD_ART_RE, seg);
  const nonLatinN = koN + kanaN + hanN + Object.values(otherN).reduce((a, b) => a + b, 0);

  let dom = null;
  if ((kanaN >= 2 && kanaN * 3 >= hanN && kanaN >= koN && kanaN * 2 >= topOtherN) ||
      (kanaN >= 1 && hanN >= 2 && koN === 0 && topOtherN === 0)) {
    dom = "ja";
  } else if (koN >= 2 && koN >= hanN && koN * 2 >= topOtherN) {
    dom = "ko";
  } else if (hanN >= 2 && hanN * 3 >= topOtherN && !(latinCnt >= 24 && latinWords.length >= 4 && hanN * 4 < latinCnt)) {
    dom = "zh";
  } else if (topOtherN >= 3 && !(latinCnt >= 24 && latinWords.length >= 4 && topOtherN * 4 < latinCnt)) {
    dom = topOther;
  } else if (latinCnt >= 16 && latinWords.length >= 4 && nonLatinN > 0 && nonLatinN * 4 < latinCnt) {
    dom = "latin";
  }
  if (!dom) return [];

  const glued = (a, b, domRx) => {
    const before = a > 0 ? seg[a - 1] : "";
    const after = b < seg.length ? seg[b] : "";
    return Boolean((before && domRx.test(before)) || (after && domRx.test(after)));
  };
  const scriptOk = (s) => [...allowed].some((l) => LANG_SCRIPT[l] === s);
  const hasJaOrZh = allowed.has("ja") || allowed.has("zh");
  const hits = [];
  const addMatch = (m) => {
    const a = m.index;
    const b = a + m[0].length;
    hits.push([a, b, m[0], strip(seg.slice(Math.max(0, a - 20), b + 20))]);
  };

  if (dom === "ko") {
    for (const m of kanaRuns) {
      if (!(allowed.has("ja") && !glued(m.index, m.index + m[0].length, HANGUL_CH))) addMatch(m);
    }
    for (const m of hanRuns) {
      if (hasJaOrZh) {
        if (glued(m.index, m.index + m[0].length, HANGUL_CH) || (!allowed.has("zh") && hasZh(m[0]))) addMatch(m);
      } else addMatch(m);
    }
    for (const [s, ms] of Object.entries(otherRuns)) {
      for (const m of ms) {
        if (!(scriptOk(s) && !glued(m.index, m.index + m[0].length, HANGUL_CH))) addMatch(m);
      }
    }
  } else if (dom === "ja") {
    for (const m of koRuns) {
      if (!(allowed.has("ko") && !glued(m.index, m.index + m[0].length, KANA_RE))) addMatch(m);
    }
    if (!allowed.has("zh") && JA_HAN.size) {
      for (const m of hanRuns) {
        if ([...m[0]].some((ch) => !JA_HAN.has(ch))) addMatch(m);
      }
    }
    for (const [s, ms] of Object.entries(otherRuns)) {
      for (const m of ms) {
        if (!(scriptOk(s) && !glued(m.index, m.index + m[0].length, KANA_RE))) addMatch(m);
      }
    }
  } else if (dom === "zh") {
    for (const m of koRuns) {
      if (!(allowed.has("ko") && !glued(m.index, m.index + m[0].length, HAN_RUN))) addMatch(m);
    }
    for (const m of kanaRuns) {
      if (!(allowed.has("ja") && !glued(m.index, m.index + m[0].length, HAN_RUN))) addMatch(m);
    }
    for (const [s, ms] of Object.entries(otherRuns)) {
      for (const m of ms) {
        if (!(scriptOk(s) && !glued(m.index, m.index + m[0].length, HAN_RUN))) addMatch(m);
      }
    }
  } else if (dom in SCRIPT_RANGES) {
    const domRx = SCRIPT_RE[dom];
    for (const m of koRuns) {
      if (!(allowed.has("ko") && !glued(m.index, m.index + m[0].length, domRx))) addMatch(m);
    }
    for (const m of kanaRuns) {
      if (!(allowed.has("ja") && !glued(m.index, m.index + m[0].length, domRx))) addMatch(m);
    }
    for (const m of hanRuns) {
      if (!(hasJaOrZh && !glued(m.index, m.index + m[0].length, domRx))) addMatch(m);
    }
    for (const [s, ms] of Object.entries(otherRuns)) {
      if (s === dom) continue;
      for (const m of ms) {
        if (!(scriptOk(s) && !glued(m.index, m.index + m[0].length, domRx))) addMatch(m);
      }
    }
  } else if (dom === "latin") {
    for (const m of koRuns) if (!allowed.has("ko")) addMatch(m);
    for (const m of kanaRuns) if (!allowed.has("ja")) addMatch(m);
    for (const m of hanRuns) if (!hasJaOrZh) addMatch(m);
    for (const [s, ms] of Object.entries(otherRuns)) {
      if (!scriptOk(s)) for (const m of ms) addMatch(m);
    }
  }

  hits.sort((x, y) => x[0] - y[0]);
  return hits;
}

function maskArtifactUnit(unit, allowed, allowQuotes) {
  const spans = mergeSpans([
    ...findAll(INLINE_CODE, unit).map((m) => [m.index, m.index + m[0].length]),
    ...pathSpans(unit),
    ...mdLinkDests(unit),
  ]);
  let u = unit;
  if (spans.length) {
    const parts = [];
    let pos = 0;
    for (const [a, b] of spans) {
      parts.push(unit.slice(pos, a), " ".repeat(cpLen(unit.slice(a, b))));
      pos = b;
    }
    parts.push(unit.slice(pos));
    u = parts.join("");
  }
  const blankIfPure = (m0, inner) =>
    inner && HAS_LETTER_RE.test(inner) && !scanSegmentMixed(inner, allowed).length ? " ".repeat(m0.length) : m0;
  u = u.replace(PAREN_GLOSS_RE, (m0, inner) => (SENT_BREAK_ART_RE.test(inner) ? m0 : blankIfPure(m0, inner)));
  if (allowQuotes) {
    u = u.replace(ART_QUOTE_RE, (m0, ...groups) => {
      const inner = groups.slice(0, 6).find((v) => v !== undefined) || "";
      return blankIfPure(m0, inner);
    });
  }
  return u;
}

function extractCodeStrings(line, mode) {
  const out = [];
  const n = line.length;
  let i = 0;
  const allowSingle = mode !== "code-json";
  const allowBacktick = mode === "code-c" || mode === "code-php";
  const allowTriple = mode === "code-hash";
  while (i < n) {
    const ch = line[i];
    if (((mode === "code-c" || mode === "code-php") && (line.startsWith("//", i) || line.startsWith("/*", i))) ||
        ((mode === "code-hash" || mode === "code-php") && ch === "#") ||
        (mode === "code-dash" && line.startsWith("--", i))) {
      break;
    }
    if (allowTriple && (line.startsWith('"""', i) || line.startsWith("'''", i))) {
      const q3 = line.slice(i, i + 3);
      const end = line.indexOf(q3, i + 3);
      if (end < 0) break;
      out.push(line.slice(i + 3, end));
      i = end + 3;
      continue;
    }
    if (ch === '"' || (ch === "'" && allowSingle && (i === 0 || !/[A-Za-z0-9_]/.test(line[i - 1]))) ||
        (ch === "`" && allowBacktick)) {
      const q = ch;
      let j = i + 1;
      let closed = false;
      while (j < n) {
        const c = line[j];
        if (c === "\\" && j + 1 < n) {
          j += 2;
          continue;
        }
        if (c === q) {
          closed = true;
          break;
        }
        j++;
      }
      if (!closed) {
        i++;
        continue;
      }
      let val = line.slice(i + 1, j);
      if (q === "`") val = val.replace(TEMPLATE_INTERP_RE, " ");
      out.push(val);
      i = j + 1;
      continue;
    }
    i++;
  }
  return out;
}

function splitMdTableCells(line) {
  const kept = [];
  const masked = line.replace(INLINE_CODE, (m0) => {
    kept.push(m0);
    return String.fromCharCode(0xe200 + kept.length - 1);
  });
  return masked.split(/(?<!\\)\|/).map((cell) => {
    kept.forEach((piece, k) => {
      cell = cell.split(String.fromCharCode(0xe200 + k)).join(piece);
    });
    return cell;
  }).filter((cell) => strip(cell));
}

/**
 * Find suspected intra-unit mixed-script leaks in edited/written file text.
 * Never mutates files; returns up to 20 deduplicated [kind, token, snippet] hits.
 */
export function checkArtifact(newText, opts = {}) {
  if (typeof newText !== "string" || !strip(newText)) return [];
  const path = opts.path ?? "";
  const mode = artifactMode(path);
  if (!mode) return [];
  const allowed = new Set(opts.allowed || []);
  const oldText = typeof opts.oldText === "string" ? opts.oldText : "";
  const oldLines = new Set(splitlines(oldText).map((l) => strip(l)).filter(Boolean));
  const oldTokens = oldText ? artifactNonLatinTokens(oldText) : new Set();

  const hits = [];
  const seen = new Set();

  const scanUnit = (unit, kind, allowQuotes) => {
    if (hits.length >= 20 || !unit || !strip(unit)) return;
    const masked = maskArtifactUnit(unit, allowed, allowQuotes);
    for (const seg of masked.split(ARROW_SEP_RE)) {
      if (!seg || !strip(seg)) continue;
      for (const [, , tok, snippet] of scanSegmentMixed(seg, allowed)) {
        if (oldText && (oldTokens.has(tok) || oldText.includes(tok))) continue;
        const key = `${kind}\u0000${tok}`;
        if (!seen.has(key)) {
          seen.add(key);
          hits.push([kind, tok, snippet]);
          if (hits.length >= 20) return;
        }
      }
    }
  };

  const scanSentences = (text, kind, allowQuotes) => {
    for (const [a, b] of sentences(text)) {
      scanUnit(text.slice(a, b), kind, allowQuotes);
      if (hits.length >= 20) return;
    }
  };

  if (mode === "doc") {
    const body = stripFrontmatter(newText);
    const parts = splitCodeBlocks(body);
    for (let idx = 0; idx < parts.length; idx += 2) {
      const lines = splitlines(parts[idx]);
      const tech = technicalLines(lines);
      for (let j = 0; j < lines.length; j++) {
        if (tech.has(j)) continue;
        const line = lines[j];
        const s = strip(line);
        if (!s || oldLines.has(s)) continue;
        if (s.includes("|") && (s.startsWith("|") || s.split("|").length - 1 >= 2) && !MD_SEP_ROW_RE.test(s)) {
          for (const cell of splitMdTableCells(line)) {
            scanUnit(cell, "artifact-doc", true);
            if (hits.length >= 20) return hits;
          }
        } else {
          scanSentences(line, "artifact-doc", true);
          if (hits.length >= 20) return hits;
        }
      }
    }
    return hits;
  }

  let inBlock = null;
  for (const line of splitlines(newText)) {
    const s = strip(line);
    const oldSkip = !s || oldLines.has(s);
    let commentBody = null;
    if (inBlock === "c") {
      const end = s.indexOf("*/");
      if (end >= 0) {
        commentBody = s.slice(0, end).replace(/^[*\t ]+/, "");
        inBlock = null;
      } else {
        commentBody = s.replace(/^[*\t ]+/, "");
      }
    } else if (inBlock === "html") {
      const end = s.indexOf("-->");
      if (end >= 0) {
        commentBody = strip(s.slice(0, end));
        inBlock = null;
      } else {
        commentBody = s;
      }
    } else if ((mode === "code-c" || mode === "code-php") && s.startsWith("/*")) {
      const after = s.slice(2);
      const end = after.indexOf("*/");
      if (end >= 0) commentBody = after.slice(0, end).replace(/^[ *]+|[ *]+$/g, "");
      else {
        commentBody = after.replace(/^[*\t ]+/, "");
        inBlock = "c";
      }
    } else if (mode === "code-html" && s.startsWith("<!--")) {
      const after = s.slice(4);
      const end = after.indexOf("-->");
      if (end >= 0) commentBody = strip(after.slice(0, end));
      else {
        commentBody = strip(after);
        inBlock = "html";
      }
    } else if ((mode === "code-c" || mode === "code-php") && s.startsWith("//")) {
      commentBody = s.replace(/^[/\t ]+/, "");
    } else if ((mode === "code-hash" || mode === "code-php") && s.startsWith("#")) {
      if (!s.startsWith("#!") && !HASH_PRAGMA_RE.test(s)) commentBody = s.replace(/^[#\t ]+/, "");
    } else if (mode === "code-dash" && s.startsWith("--")) {
      commentBody = s.replace(/^[-\t ]+/, "");
    }

    if (oldSkip) continue;
    if (commentBody !== null) {
      if (strip(commentBody)) {
        scanSentences(commentBody, "artifact-comment", true);
        if (hits.length >= 20) return hits;
      }
      continue;
    }
    if (CODE_SKIP_LINE_RE.test(line)) continue;
    for (const val of extractCodeStrings(line, mode)) {
      if (val.length < 3 || isTechnical(val)) continue;
      for (const piece of val.split(/\\[nr]/)) {
        if (strip(piece)) {
          scanSentences(piece, "artifact-string", false);
          if (hits.length >= 20) return hits;
        }
      }
    }
  }
  return hits;
}

function parseApplyPatch(patchText) {
  const edits = [];
  let curPath = null;
  let oldLines = [];
  let newLines = [];
  const flush = () => {
    if (curPath !== null && newLines.length) edits.push([curPath, newLines.join("\n"), oldLines.join("\n")]);
    curPath = null;
    oldLines = [];
    newLines = [];
  };
  for (const line of splitlines(patchText)) {
    if (line.startsWith("*** Update File: ")) {
      flush();
      curPath = line.slice("*** Update File: ".length).trim();
    } else if (line.startsWith("*** Add File: ")) {
      flush();
      curPath = line.slice("*** Add File: ".length).trim();
    } else if (line.startsWith("*** Delete File: ") || line.startsWith("*** End Patch")) {
      flush();
    } else if (line.startsWith("*** Move to: ")) {
      curPath = line.slice("*** Move to: ".length).trim();
    } else if (curPath !== null) {
      if (line.startsWith("@@") || line.startsWith("\\ No newline")) continue;
      if (line.startsWith("+") && !line.startsWith("+++")) newLines.push(line.slice(1));
      else if (line.startsWith("-") && !line.startsWith("---")) oldLines.push(line.slice(1));
      else if (line.startsWith(" ")) {
        oldLines.push(line.slice(1));
        newLines.push(line.slice(1));
      }
    }
  }
  flush();
  return edits;
}

/** Extract [[path, newText, oldText], ...] edits from a host tool call payload. */
export function extractArtifactEdits(toolName, toolInput) {
  const name = String(toolName || "").trim().toLowerCase();
  if (ART_IGNORE_TOOLS.has(name)) return [];
  let inp = toolInput;
  if (typeof inp === "string") {
    const s = inp.trim();
    if (s.startsWith("{") || s.startsWith("[")) {
      try {
        inp = JSON.parse(s);
      } catch {
        inp = s;
      }
    }
  }
  if (typeof inp === "string") return inp.includes("*** Begin Patch") ? parseApplyPatch(inp) : [];
  if (!inp || typeof inp !== "object" || Array.isArray(inp)) return [];
  for (const k of ["patch", "input", "diff"]) {
    if (typeof inp[k] === "string" && inp[k].includes("*** Begin Patch")) return parseApplyPatch(inp[k]);
  }
  let path = "";
  for (const k of ["file_path", "path", "filePath", "notebook_path", "target_file", "filename", "file"]) {
    if (typeof inp[k] === "string" && inp[k].trim()) {
      path = inp[k].trim();
      break;
    }
  }
  const pickStr = (obj, keys, nonEmpty = true) => {
    for (const k of keys) {
      if (typeof obj[k] === "string" && (!nonEmpty || obj[k])) return obj[k];
    }
    return "";
  };
  const newKeys = ["new_string", "new_str", "replacement", "new_text", "content", "new_source"];
  const oldKeys = ["old_string", "old_str", "target", "old_text"];
  if (Array.isArray(inp.edits)) {
    const edits = [];
    for (const item of inp.edits) {
      if (!item || typeof item !== "object" || Array.isArray(item)) continue;
      let itemPath = path;
      for (const k of ["file_path", "path", "filePath", "target_file", "filename", "file"]) {
        if (typeof item[k] === "string" && item[k].trim()) {
          itemPath = item[k].trim();
          break;
        }
      }
      const newText = pickStr(item, newKeys, true);
      const oldText = pickStr(item, oldKeys, false);
      if (newText && (itemPath || ART_EDIT_TOOLS.has(name))) edits.push([itemPath, newText, oldText]);
    }
    return edits;
  }
  const newText = pickStr(inp, newKeys, true);
  const oldText = pickStr(inp, oldKeys, false);
  return newText && (path || ART_EDIT_TOOLS.has(name)) ? [[path, newText, oldText]] : [];
}

/** Non-forcing advisory listing up to 8 distinct suspected mixed-script tokens. */
export function artifactFeedback(hits, path = "", target = "ko") {
  const words = [];
  for (const h of hits) {
    const w = String(h[1]).trim();
    if (w && !words.includes(w)) words.push(w);
  }
  if (!words.length) return "";
  const shown = words.slice(0, 8).map((w) => "`" + w + "`").join(", ");
  const label = String(path || "").trim();
  if (target === "ko") {
    const loc = label ? "`" + label + "`" : "편집한 파일";
    return `[pure-language] ${loc}에 다른 문자 체계가 섞인 것으로 보이는 표현이 있습니다: ${shown}. 의도한 표기라면 그대로 두고, 실수로 섞였다면 고쳐 주세요.`;
  }
  if (target === "ja") {
    const loc = label ? "`" + label + "`" : "編集したファイル";
    return `[pure-language] ${loc}に異なる文字体系が混入した疑いがあります: ${shown}。意図的な表記ならそのままにし、誤混入なら修正してください。`;
  }
  if (target === "zh") {
    const loc = label ? "`" + label + "`" : "编辑的文件";
    return `[pure-language] ${loc}中疑似混入了其他文字体系: ${shown}。如有意保留请忽略，若为误混请修正。`;
  }
  const loc = label ? "`" + label + "`" : "the edited file";
  return `[pure-language] Suspected mixed-script text in ${loc}: ${shown}. If intentional, leave it as is; otherwise fix it.`;
}
