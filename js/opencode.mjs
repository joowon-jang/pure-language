// pure-language server plugin for OpenCode v2 (@opencode/plugin).
//
//   session "prompt"          pick the turn language from the user prompt
//   session "context"         inject the language guard into input.system
//   tool    "execute.after"   remember tool output (verbatim quotes allowed) + attach reminder
//   session "experimental.idle" check finished reply and steer a correction when it leaks
//
// Settings: ~/.config/opencode/pure-language.json (or $OPENCODE_CONFIG_DIR),
// plugin options in cli.json/opencode config, or ~/.pure-language/settings.json.
import { homedir } from "node:os";
import { dirname, join } from "node:path";
import * as E from "./engine.mjs";
import { loadSettings } from "./settings.mjs";
import { Turns, toolText, toolReminder, checkToolArtifacts, feedback, worthAsking, engineOpts, debug } from "./common.mjs";

/** Settings file paths checked by the OpenCode v2 adapter (later wins). */
export function _configPaths() {
  const home = homedir();
  const configDir = process.env.OPENCODE_CONFIG_DIR
    || join(process.env.XDG_CONFIG_HOME || join(home, ".config"), "opencode");
  return [join(home, ".pure-language", "settings.json"), join(configDir, "pure-language.json")];
}

function messageText(m) {
  if (!m) return "";
  if (typeof m.content === "string") return m.content;
  if (Array.isArray(m.content)) {
    return m.content
      .filter((b) => b && b.type === "text" && typeof b.text === "string")
      .map((b) => b.text)
      .join("\n");
  }
  return typeof m.text === "string" ? m.text : "";
}

function lastUserText(messages) {
  if (!Array.isArray(messages)) return "";
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (!m || (m.role !== "user" && m.type !== "user")) continue;
    const text = messageText(m);
    if (!text.trim() || text.trimStart().startsWith("[pure-language]")) continue;
    return text;
  }
  return "";
}

function appendToolReminder(result, reminder) {
  if (!reminder || !result || typeof result !== "object") return result;
  if (typeof result.content === "string" && (result.content.trim() || typeof result.output !== "string")) {
    const base = result.content.trimEnd();
    return { ...result, content: base ? `${base}\n\n${reminder}` : reminder };
  }
  if (Array.isArray(result.content)) {
    return { ...result, content: [...result.content, { type: "text", text: reminder }] };
  }
  if (typeof result.output === "string" && result.content === undefined) {
    const base = result.output.trimEnd();
    return { ...result, output: base ? `${base}\n\n${reminder}` : reminder };
  }
  return result;
}

const loadCfg = (options) =>
  loadSettings(_configPaths(), options && typeof options === "object" ? options : null);

export default {
  id: "pure-language",
  async setup(ctx) {
    const turns = new Turns();
    let cfg = loadCfg(ctx?.options);
    const regs = [];

    const register = async (domain, name, handler) => {
      if (!domain || typeof domain.hook !== "function") return;
      const reg = await domain.hook(name, handler);
      if (reg && typeof reg.dispose === "function") regs.push(reg);
    };

    const beginTurn = (sessionID, text) => {
      cfg = loadCfg(ctx?.options);
      const guard = turns.start(sessionID, text, cfg);
      const turn = turns.get(sessionID);
      if (turn) {
        turn.guard = guard;
        turn.lastCheckedMsgId = null;
      }
      return { guard, turn };
    };

    await register(ctx?.session, "prompt", (input) => {
      const sessionID = input?.sessionID;
      if (!sessionID) return;
      const text = typeof input?.prompt?.text === "string" ? input.prompt.text : "";
      if (text.trimStart().startsWith("[pure-language]")) return;
      if (!text.trim() && turns.get(sessionID)) return;
      const { guard, turn } = beginTurn(sessionID, text);
      debug("opencode prompt", sessionID, turn?.target, turn ? [...turn.allowed].join(",") : "", guard ? "guard" : "skip");
    });

    await register(ctx?.session, "context", (input) => {
      const sessionID = input?.sessionID;
      if (!sessionID) return;
      let turn = turns.get(sessionID);
      if (!turn && Array.isArray(input?.messages)) {
        const fallbackText = lastUserText(input.messages);
        if (fallbackText) turn = beginTurn(sessionID, fallbackText).turn;
      }
      if (!turn || turn.skip) return;
      const req = E.requestedLanguages(turn.text || "");
      const allowed = new Set([turn.target, ...req]);
      const guard = turn.asked
        ? E.guardFor(turn.target, allowed, true)
        : (turn.guard || E.guardFor(turn.target, allowed, Boolean(turn.leaked)));
      if (!guard || !Array.isArray(input.system)) return;
      if (!input.system.some((p) => p && p.type === "text" && p.text === guard)) {
        input.system.push({ type: "text", text: guard });
      }
      debug("opencode context", sessionID, turn.target, "system+1");
    });

    await register(ctx?.tool, "execute.after", (input) => {
      const sessionID = input?.sessionID;
      if (!sessionID) return;
      const out = toolText(
        input.status === "completed" ? input.result : [input.error?.message, input.error],
      ).join("\n");
      turns.addTool(sessionID, out);
      const turn = turns.get(sessionID);
      const art = checkToolArtifacts(
        input.tool || input.name,
        input.args ?? input.input ?? input.arguments,
        turn,
        cfg,
        { sessionId: sessionID, logPath: join(dirname(_configPaths()[1]), "pure-language.log") },
      );
      if (input.status === "completed" && input.result && typeof input.result === "object") {
        const rem = toolReminder(turn, out, cfg);
        const note = [art, rem].filter(Boolean).join("\n\n");
        if (note) input.result = appendToolReminder(input.result, note);
      }
    });

    await register(ctx?.session, "experimental.idle", async (input) => {
      const sessionID = input?.sessionID;
      const turn = turns.get(sessionID);
      if (!turn || turn.skip || turn.asked || cfg.stop_action === "off") return;
      if (typeof ctx?.session?.context !== "function") return;
      let raw;
      try {
        raw = await ctx.session.context({ sessionID });
      } catch (exc) {
        debug("opencode idle context failed:", exc?.message || exc);
        return;
      }
      const msgs = Array.isArray(raw) ? raw : Array.isArray(raw?.data) ? raw.data : [];
      let assistantMsg = null;
      for (let i = msgs.length - 1; i >= 0; i--) {
        const m = msgs[i];
        if (!m) continue;
        if (m.type === "user" || m.role === "user") break;
        if (m.type === "assistant" || m.role === "assistant") {
          assistantMsg = m;
          break;
        }
      }
      if (!assistantMsg || assistantMsg.id === turn.lastCheckedMsgId) return;
      if (assistantMsg.error || assistantMsg.finish === "tool-calls") return;
      const text = messageText(assistantMsg);
      if (!text.trim()) return;
      turn.lastCheckedMsgId = assistantMsg.id;
      const hits = E.leaks(text, engineOpts(turn, cfg));
      if (hits.length) turn.leaked = true;
      debug("opencode idle", sessionID, `hits=${hits.length}`);
      if (!worthAsking(hits, cfg)) return;
      turn.asked = true;
      try {
        await ctx.session?.synthetic?.({
          sessionID,
          text: feedback(turn.target, hits, false),
          description: "pure-language language correction",
          metadata: { source: "pure-language" },
          delivery: "steer",
          resume: true,
        });
      } catch (exc) {
        debug("opencode synthetic failed:", exc?.message || exc);
      }
    });

    return async () => {
      for (const reg of regs.splice(0)) {
        try {
          if (typeof reg?.dispose === "function") await reg.dispose();
        } catch {
          /* ignore disposal failures */
        }
      }
    };
  },
};
