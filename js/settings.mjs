// Settings shared by the JavaScript adapters (mirrors engine/settings.py).
import { readFileSync } from "node:fs";
import { normalizeLanguage } from "./engine.mjs";

export const DEFAULTS = {
  default_language: "en", // ISO 639-1 code (en, ko, ja, zh, ...) used when a message is too short to detect and no earlier turn exists
  rewrite: true,          // rewrite unfixable lines with a model before the answer is kept
  rewrite_model: "",      // Pi / Oh My Pi / DeepSeek Harness: model for rewriting ("provider/id"); empty = current model
                          // OpenClaw: model ref for api.runtime.llm.complete; empty = agent default
  timeout: 15,            // seconds for the rewrite call
  max_lines: 20,          // most lines per rewrite call
  stop_action: "rewrite", // when a rewrite is impossible: "rewrite" asks the model to restate, "off" does not
  stop_min_hits: 1,       // distinct leaked words before asking for a restatement (wrong-language reply always)
  local_fix: "fallback",  // "fallback": the model rewrites every leaking line, rules only when it cannot;
                          // "first": word tables and Hanja readings first (cheaper, can read awkwardly)
  tool_reminder: true,    // OpenCode / DeepSeek Harness: append a one-line language rule after tool results
  stream_buffer: true,    // DeepSeek Harness: buffer each text block in llm/stream so leaks are fixed before display
  mark: false,            // put ⚠ after a leak neither the model nor the rules could fix (default: leave as written)
  log: false,             // write artifact_check hit snippets to pure-language.log
  artifact_check: "off",  // "off" | "log" | "warn": check edited files for mixed scripts
};

/** Merge JSON files (later wins), inline settings, and PURE_LANGUAGE_CONFIG over DEFAULTS. */
export function loadSettings(paths = [], inline = null) {
  const cfg = { ...DEFAULTS };
  const env = process.env.PURE_LANGUAGE_CONFIG;
  const merge = (data, skipNullish = false) => {
    if (data && typeof data === "object" && !Array.isArray(data)) {
      for (const [k, v] of Object.entries(data)) {
        if (k in DEFAULTS && (!skipNullish || (v !== null && v !== undefined))) cfg[k] = v;
      }
    }
  };
  const mergeFile = (p) => {
    try {
      merge(JSON.parse(readFileSync(p, "utf8")));
    } catch {
      /* missing or invalid file: ignore */
    }
  };
  for (const p of paths) mergeFile(p);
  merge(inline, true);
  if (env) mergeFile(env);
  const int = (v, d) =>
    typeof v === "boolean" || v === null || v === "" || typeof v === "object" || !Number.isFinite(Number(v))
      ? d
      : Math.trunc(Number(v));
  cfg.timeout = Math.max(5, Math.min(25, int(cfg.timeout, DEFAULTS.timeout)));
  cfg.max_lines = Math.max(1, int(cfg.max_lines, DEFAULTS.max_lines));
  cfg.stop_min_hits = Math.max(1, int(cfg.stop_min_hits, DEFAULTS.stop_min_hits));
  cfg.default_language = normalizeLanguage(cfg.default_language);
  cfg.rewrite_model = typeof cfg.rewrite_model === "string" ? cfg.rewrite_model.trim() : "";
  if (cfg.stop_action !== "rewrite" && cfg.stop_action !== "off") cfg.stop_action = "rewrite";
  if (cfg.local_fix !== "fallback" && cfg.local_fix !== "first") cfg.local_fix = "fallback";
  if (cfg.artifact_check !== "off" && cfg.artifact_check !== "log" && cfg.artifact_check !== "warn") {
    cfg.artifact_check = "off";
  }
  for (const k of ["rewrite", "tool_reminder", "stream_buffer", "mark", "log"]) {
    if (typeof cfg[k] !== "boolean") cfg[k] = DEFAULTS[k];
  }
  return cfg;
}
