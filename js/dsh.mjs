// pure-language plugin for DeepSeek Harness (dsh / Cordis).
//
//   agent/inbox/inserted  pick the turn language before systemPrompt.assemble() runs
//   systemPrompt.section  inject the language guard into the assembled system prompt
//   tools/post-execute    remember tool output (verbatim quotes allowed) + attach reminder
//   llm/stream            buffer text blocks in-stream, clean/rewrite before display/save
//   agent/turn-stopping   steer a correction if the finished reply still leaks
//
// Settings: ~/.dsh/pure-language.json (or $DSH_HOME), cordis.patch.yml config,
// or ~/.pure-language/settings.json.
import { randomUUID } from "node:crypto";
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import * as E from "./engine.mjs";
import { loadSettings } from "./settings.mjs";
import { wholeHits, Turns, toolText, toolReminder, checkToolArtifacts, makeRewriter, parseLines, cleanAnswer, feedback, worthAsking, engineOpts, debug } from "./common.mjs";

export const name = "pure-language";
export const inject = ["llm", "systemPrompt"];

/** Settings file paths checked by the DeepSeek Harness adapter (later wins). */
export function _configPaths() {
  const home = homedir();
  const dshHome = process.env.DSH_HOME || join(home, ".dsh");
  return [join(home, ".pure-language", "settings.json"), join(dshHome, "pure-language.json")];
}

function makeNoticeMessage(text, summary) {
  return Object.freeze({
    id: randomUUID(),
    role: "user",
    content: Object.freeze([Object.freeze({ type: "text", text })]),
    source: Object.freeze({ kind: "pure-language", form: "notice", summary }),
  });
}

function blocksText(blocks) {
  if (!Array.isArray(blocks)) return typeof blocks === "string" ? blocks : "";
  return blocks
    .filter((b) => b && b.type === "text" && typeof b.text === "string")
    .map((b) => b.text)
    .join("\n");
}

function sessionOf(agent) {
  return agent?.session?.id || agent?.id || "default";
}

function parseRoute(spec) {
  if (typeof spec !== "string" || !spec.trim()) return null;
  const idx = spec.indexOf("/");
  if (idx <= 0 || idx === spec.length - 1) return null;
  const provider = spec.slice(0, idx).trim();
  const model = spec.slice(idx + 1).trim();
  return provider && model ? { provider, model } : null;
}

const loadCfg = (config) =>
  loadSettings(_configPaths(), config && typeof config === "object" ? config : null);

export function apply(ctx, config = {}) {
  const turns = new Turns();
  const ownRequests = new WeakSet();
  let cfg = loadCfg(config);

  const startTurn = (agent, message) => {
    if (!agent || !message || message?.source?.kind !== "user") return null;
    const sid = sessionOf(agent);
    const text = blocksText(message.content);
    if (text.trimStart().startsWith("[pure-language]")) return turns.get(sid) || null;
    const existing = turns.get(sid);
    if (!text.trim() && existing) return existing;
    if (existing && (existing.lastUserMsg === message || (message.id && existing.lastUserMsgId === message.id))) {
      return existing;
    }
    cfg = loadCfg(config);
    const guard = turns.start(sid, text, cfg);
    const turn = turns.get(sid);
    if (turn) {
      turn.guard = guard;
      turn.lastUserMsg = message;
      turn.lastUserMsgId = message.id || null;
    }
    debug("dsh startTurn", sid, turn?.target, turn ? [...turn.allowed].join(",") : "", guard ? "guard" : "skip");
    return turn;
  };

  ctx.on("agent/inbox/inserted", ({ agent, message }) => {
    startTurn(agent, message);
  });

  ctx.on("agent/pre-step", async ({ agent, messages }, next) => {
    if (Array.isArray(messages)) {
      for (let i = messages.length - 1; i >= 0; i--) {
        if (messages[i]?.source?.kind === "user") {
          startTurn(agent, messages[i]);
          break;
        }
      }
    }
    return next();
  });

  ctx.systemPrompt.section({
    name: "pure-language",
    order: 10150,
    interpolate: false,
    text: (assembleCtx) => {
      const agent = assembleCtx?.agent;
      if (!agent) return "";
      const sid = sessionOf(agent);
      let turn = turns.get(sid);
      if (!turn) {
        const pending = [...(agent.inbox?.nextTurn || []), ...(agent.inbox?.nextStep || [])];
        for (let i = pending.length - 1; i >= 0; i--) {
          if (pending[i]?.source?.kind === "user") {
            turn = startTurn(agent, pending[i]);
            break;
          }
        }
      }
      if (!turn || turn.skip) return "";
      const req = E.requestedLanguages(turn.text || "");
      const allowed = new Set([turn.target, ...req]);
      return turn.asked
        ? E.guardFor(turn.target, allowed, true)
        : (turn.guard || E.guardFor(turn.target, allowed, Boolean(turn.leaked)));
    },
  });

  ctx.on("tools/post-execute", async (exec, result, next) => {
    let out = "";
    let art = "";
    const agent = exec?.agent;
    const sid = agent ? sessionOf(agent) : "default";
    const turn = agent ? turns.get(sid) : null;
    if (agent) {
      out = toolText(result?.content ?? result).join("\n");
      turns.addTool(sid, out);
      art = checkToolArtifacts(exec?.name, exec?.arguments, turn, cfg, {
        sessionId: sid,
        logPath: join(dirname(_configPaths()[1]), "pure-language.log"),
      });
    }
    const downstream = await next();
    if (!agent) return downstream;
    const rem = toolReminder(turn, out, cfg);
    const added = [];
    if (rem) added.push(makeNoticeMessage(rem, "language reminder"));
    if (art) added.push(makeNoticeMessage(art, "artifact check"));
    if (!added.length) return downstream;
    return {
      ...(downstream || { kind: "accept" }),
      additionalContexts: [...added, ...(downstream?.additionalContexts ?? [])],
    };
  });

  function fuseSignal(a, b) {
    if (!a) return b;
    if (!b) return a;
    if (typeof AbortSignal.any === "function" && a instanceof AbortSignal && b instanceof AbortSignal) {
      return AbortSignal.any([a, b]);
    }
    return a;
  }

  async function completeWithRoute(route, system, user, maxTokens, signal, reqOptions) {
    const callSignal = fuseSignal(signal, reqOptions?.signal);
    const sessionId = reqOptions?.sessionId;
    const call = typeof ctx.llm?.prepareCall === "function"
      ? await ctx.llm.prepareCall(
        { provider: route.provider, model: route.model, maxTokens },
        callSignal,
        (controls, modelInfo) => {
          const effort = modelInfo?.reasoning?.efforts?.[0]?.id;
          let budget = controls.maxTokens ?? maxTokens;
          if (modelInfo?.reasoning?.efforts?.length) budget = Math.max(budget, 1024);
          if (typeof modelInfo?.defaultMaxTokens === "number" && modelInfo.defaultMaxTokens > 0) {
            budget = Math.min(budget, modelInfo.defaultMaxTokens);
          }
          return {
            ...controls,
            maxTokens: budget,
            ...(effort === undefined ? {} : { reasoningEffort: effort }),
          };
        },
      )
      : null;
    const req = Object.freeze({
      ...(call ? call.config : { provider: route.provider, model: route.model, maxTokens }),
      messages: [makeNoticeMessage(user, "rewrite input")],
      system,
      ...(sessionId ? { sessionId } : {}),
      purpose: "pure-language-rewrite",
      signal: callSignal,
    });
    ownRequests.add(req);
    const stream = call ? call.stream(req) : ctx.llm.stream(req);
    let deltas = "";
    let fallbackBlocks = "";
    for await (const chunk of stream) {
      if (!chunk) continue;
      if (chunk.type === "text-delta" && typeof chunk.text === "string") {
        deltas += chunk.text;
      } else if (chunk.type === "block-end" && chunk.block?.type === "text" && typeof chunk.block.text === "string") {
        fallbackBlocks += chunk.block.text;
      } else if (chunk.type === "finish" && (chunk.reason?.kind === "error" || chunk.reason?.kind === "aborted")) {
        throw new Error(chunk.reason.failure?.message || chunk.reason.kind);
      }
    }
    return deltas || fallbackBlocks;
  }

  function rewriterFor(options) {
    return makeRewriter(async (system, user, maxTokens, signal, count) => {
      const candidates = [];
      const add = (r) => {
        if (r && !candidates.some((x) => x.provider === r.provider && x.model === r.model)) candidates.push(r);
      };
      add(parseRoute(cfg.rewrite_model));
      if (options?.provider && options?.model) add({ provider: options.provider, model: options.model });
      if (!candidates.length) throw new Error("no model route available");
      let last;
      let badText;
      for (const route of candidates) {
        if (signal?.aborted || options?.signal?.aborted) break;
        try {
          const text = await completeWithRoute(route, system, user, maxTokens, signal, options);
          if (parseLines(text, count)) return text;
          badText = text;
          debug("dsh rewrite with", `${route.provider}/${route.model}`, "returned invalid JSON; trying next route");
        } catch (exc) {
          last = exc;
          debug("dsh rewrite with", `${route.provider}/${route.model}`, "failed:", exc?.message || exc);
        }
      }
      if (badText !== undefined) return badText;
      throw last || new Error("rewrite failed");
    }, cfg);
  }

  ctx.on("llm/stream", (options, next) => {
    if (!options || options.purpose !== undefined || ownRequests.has(options) || !options.sessionId) {
      return next();
    }
    const turn = turns.get(options.sessionId);
    if (!turn || turn.skip) return next();

    if (cfg.stream_buffer === false) {
      return (async function* () {
        const textChunks = new Map();
        const order = [];
        let hasToolCalls = false;
        const record = (index, piece, replace = false) => {
          if (!textChunks.has(index)) {
            textChunks.set(index, "");
            order.push(index);
          }
          textChunks.set(index, replace ? piece : textChunks.get(index) + piece);
        };
        for await (const chunk of next()) {
          if (chunk) {
            if (chunk.type === "block-start" && chunk.blockType === "tool-call") hasToolCalls = true;
            else if (chunk.type === "tool-call-delta") hasToolCalls = true;
            else if (chunk.type === "text-delta" && typeof chunk.text === "string") record(chunk.index, chunk.text);
            else if (chunk.type === "block-end") {
              if (chunk.block?.type === "tool-call") hasToolCalls = true;
              else if (chunk.block?.type === "text" && typeof chunk.block.text === "string") {
                record(chunk.index, chunk.block.text, true);
              }
            } else if (chunk.type === "finish") {
              const ok = chunk.reason?.kind === "stop" || chunk.reason?.kind === "max-tokens" || !chunk.reason?.kind;
              const combined = order.map((idx) => textChunks.get(idx) || "").join("\n");
              if (ok && !hasToolCalls && combined.trim()) {
                const hits = E.leaks(combined, engineOpts(turn, cfg));
                if (hits.length) turn.leaked = true;
                turn.unresolved = hits;
              } else {
                turn.unresolved = [];
              }
            }
          }
          yield chunk;
        }
      })();
    }

    return (async function* () {
      const textBlocks = new Map();
      let hasToolCalls = false;
      let modified = false;
      const stepUnresolved = [];

      async function* flushTextBlock(index, finalBlock, allowClean) {
        const entry = textBlocks.get(index);
        const started = Boolean(entry?.started);
        const raw = typeof finalBlock?.text === "string" ? finalBlock.text : (entry?.text || "");
        textBlocks.delete(index);

        let outText = raw;
        if (allowClean && !options.signal?.aborted && raw.trim()) {
          const r = await cleanAnswer(raw, turn, cfg, cfg.rewrite ? rewriterFor(options) : null);
          if (r.hits.length) turn.leaked = true;
          if (r.left.length) stepUnresolved.push(...r.left);
          if (r.text !== raw) {
            modified = true;
            outText = r.text;
          }
        }

        if (started) yield { type: "block-start", index, blockType: "text" };
        if (outText.length > 0) yield { type: "text-delta", index, text: outText };
        if (finalBlock) yield { type: "block-end", index, block: { ...finalBlock, text: outText } };
      }

      for await (const chunk of next()) {
        if (!chunk) {
          yield chunk;
          continue;
        }
        switch (chunk.type) {
          case "block-start":
            if (chunk.blockType === "text") {
              textBlocks.set(chunk.index, { started: true, text: "" });
            } else {
              if (chunk.blockType === "tool-call") hasToolCalls = true;
              yield chunk;
            }
            break;
          case "text-delta": {
            let entry = textBlocks.get(chunk.index);
            if (!entry) {
              entry = { started: false, text: "" };
              textBlocks.set(chunk.index, entry);
            }
            if (typeof chunk.text === "string") entry.text += chunk.text;
            break;
          }
          case "tool-call-delta":
            hasToolCalls = true;
            yield chunk;
            break;
          case "block-end":
            if (chunk.block?.type === "text") {
              yield* flushTextBlock(chunk.index, chunk.block, true);
            } else {
              if (chunk.block?.type === "tool-call") hasToolCalls = true;
              yield chunk;
            }
            break;
          case "finish": {
            const ok = chunk.reason?.kind !== "error" && chunk.reason?.kind !== "aborted";
            for (const index of [...textBlocks.keys()]) {
              yield* flushTextBlock(index, null, ok);
            }
            turn.unresolved = ok && !hasToolCalls ? stepUnresolved : [];
            if (modified && chunk.replayState !== undefined) {
              yield { type: "finish", reason: chunk.reason };
            } else {
              yield chunk;
            }
            break;
          }
          default:
            yield chunk;
            break;
        }
      }

      // Defensive flush if stream ended cleanly without a finish chunk.
      for (const index of [...textBlocks.keys()]) {
        yield* flushTextBlock(index, null, false);
      }
    })();
  });

  ctx.on("agent/turn-stopping", async ({ agent }) => {
    const turn = turns.get(sessionOf(agent));
    if (!turn || turn.skip || turn.asked) return;
    // With stream_buffer the text was fixed before display: words left unfixed only tighten
    // the next turn's rule; only a reply still in another language altogether is asked for.
    const left = cfg.stream_buffer === false ? turn.unresolved : wholeHits(turn.unresolved);
    if (!worthAsking(left, cfg)) return;
    turn.asked = true;
    const msg = feedback(turn.target, left, false);
    turn.unresolved = [];
    debug("dsh restatement requested", sessionOf(agent));
    try {
      agent.steer(makeNoticeMessage(msg, "language correction"));
    } catch (exc) {
      debug("dsh steer failed:", exc?.message || exc);
    }
  });
}

export default { name, inject, apply };
