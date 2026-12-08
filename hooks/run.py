#!/usr/bin/env python3
"""pure-language hook for Claude Code and Codex.

    run.py prompt   UserPromptSubmit: pick the turn language, inject the guard
    run.py stop     Stop: check the finished answer; if other languages leaked in and the
                    host could not fix it in place, ask for the replacements only
    run.py tool     PostToolUse: a progress note in another language gets a correction
                    next to the tool result
    run.py display  MessageDisplay (Claude Code): leaked lines are rewritten before they
                    are shown, by a small model through the user's own `claude`

Claude Code shows the fixed text in place (the transcript keeps the original), so the
Stop step asks for no correction there. Codex cannot replace an answer, so its Stop step
asks the model to restate the leaked sentences. Standard library only; never fails the
host (always exit 0).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from engine import core as E          # noqa: E402
from engine import settings as S      # noqa: E402


def _is_codex(data):
    # Codex sets PLUGIN_ROOT and sends turn_id; Claude Code sends prompt_id with every event
    # and turn_id with MessageDisplay only
    if os.environ.get("PLUGIN_ROOT"):
        return True
    return "turn_id" in data and "prompt_id" not in data and data.get("hook_event_name") != "MessageDisplay"


def _settings(codex):
    home = os.path.expanduser("~")
    if codex:
        base = os.environ.get("CODEX_HOME") or os.path.join(home, ".codex")
    else:
        base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude")
    return S.load([os.path.join(base, "pure-language.json")]), base


def _data_dir():
    d = (os.environ.get("PLUGIN_DATA") or os.environ.get("CLAUDE_PLUGIN_DATA")
         or os.path.join(os.path.expanduser("~"), ".pure-language"))
    os.makedirs(d, exist_ok=True)
    return d


def _state_file(session):
    h = hashlib.sha1((session or "default").encode("utf-8")).hexdigest()[:16]
    return os.path.join(_data_dir(), "session-%s.json" % h)


def _load(session):
    try:
        with open(_state_file(session), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _write_json(path, data):
    """Write through a temporary file so a reader never sees half a file. On Windows the
    swap fails while another process has the file open (Claude Code runs the display hook
    of the next batch while one is still rewriting; a virus scanner opens new files):
    retry for up to about 1.5 s."""
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    for delay in (0.02, 0.05, 0.1, 0.2, 0.4, 0.7, 0):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if not delay:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            time.sleep(delay)


def _store(path, data):
    """Save hook state, never failing the hook: what the hook adds or shows now matters
    more than the state it keeps (a failed save used to show a batch unfixed)."""
    try:
        _write_json(path, data)
        return True
    except OSError as exc:
        sys.stderr.write("pure-language: state not saved: %s\n" % exc)
        return False


def _save(session, data):
    if not _store(_state_file(session), data):
        return
    # prune sessions idle for more than a week
    cutoff = time.time() - 7 * 86400
    for name in os.listdir(_data_dir()):
        p = os.path.join(_data_dir(), name)
        if name.startswith(("session-", "note-", "display-", "unfixed-", "pending-")):
            try:
                if os.path.getmtime(p) < cutoff:
                    os.remove(p)
            except OSError:
                pass


def _emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.flush()


def on_session(data, codex):
    """SessionStart (Claude Code): the rule once at the start of a session, and again after
    a resume, /clear or compaction. Replies drifted into another language right after the
    model read tool output, wrote code or commit messages, or saw its own earlier messages in
    that language; the per-turn rule only corrected it afterwards. The language is the one
    this session last used, else a default_language the user set; when neither is known the
    note names no language and points at the per-turn rule."""
    cfg, _ = _settings(codex)
    session = data.get("session_id") or "default"
    last = (_load(session).get("last") or {}).get(session)
    default = cfg["default_language"] if cfg["default_language"] != "en" else None
    _emit({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                  "additionalContext": E.session_note(last or default)}})


def on_prompt(data, codex):
    session = data.get("session_id") or "default"
    _unfixed_clear(session)
    _pending_sweep(session)
    return _on_prompt(data, codex)


def _on_prompt(data, codex):
    cfg, _ = _settings(codex)
    session = data.get("session_id") or "default"
    msg = data.get("prompt") or ""
    st = _load(session)
    memo = {"sticky": st.get("sticky", {}), "last": st.get("last", {})}
    target, allowed, skip = E.resolve_turn(memo, session, msg, default=cfg["default_language"])
    clean_msg = E.strip_host_notes(msg)
    st.update(sticky=memo["sticky"], last=memo["last"])
    # A host-only message (Claude Code's background-job notice, absorbed mid-turn) is not
    # a new request: keep the user's turn so the Stop check still sees what they asked.
    if clean_msg or not st.get("turn"):
        # every word of this message is allowed in this turn's answer; only the user's own
        # sentences (not pasted logs or code) carry over to later turns
        kept = st.get("user_words", [])
        words = list(dict.fromkeys([*(w.lower() for w in re.findall(r"[A-Za-z]{2,}", clean_msg)), *kept]))[:4000]
        st.update(user_words=list(dict.fromkeys([*kept, *E.own_words(clean_msg)]))[:2000], turn={
            "target": target, "allowed": sorted(allowed), "skip": skip, "text": clean_msg[:4000],
            "user": words,
            "user_cjk": sorted(set(E._CJK_RE.findall(clean_msg)) | set(E._HANGUL_RUN.findall(clean_msg)))[:400],
        })
    else:
        target, skip = st["turn"]["target"], st["turn"].get("skip", False)
    full = bool(st.pop("leaked", False))
    _save(session, st)
    if not skip:
        _emit({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                      "additionalContext": E.guard_for(target, frozenset({target} | E.requested_languages(msg)),
                                                                         full=full)}})


def _feedback(target, hits):
    name = E.LANG_NAMES.get(target, target)
    whole = [h for h in hits if str(h[0]).startswith("whole")]
    if whole:
        other = E.LANG_NAMES.get(whole[0][1], whole[0][1])
        return ("[pure-language] Your last reply was written in %s, but this conversation is in %s. "
                "Repeat the same reply in full, written in %s. Keep code blocks, commands, paths, "
                "proper nouns and acronyms as they are." % (other, name, name))
    words = []
    for h in hits:
        w = str(h[1]).strip()
        if w and w not in words:
            words.append(w)
    name = E.LANG_NAMES.get(target, target)
    shown = ", ".join("`%s`" % w for w in words[:12])
    # The reply cannot be changed any more; restating its sentences showed each one twice and
    # the reader could not tell what changed. Only the replacements are listed.
    return ("[pure-language] Your last reply mixed in text that is not %s: %s. "
            "Do not write the reply or any of its sentences again. "
            "Under a one-line heading in %s, list each of these once as `original` → its %s "
            "replacement, one per line; that is the whole correction. Keep code, paths, proper nouns "
            "and acronyms as they are." % (name, shown, name, name))


def _feedback_lines(target, lang, lines, most=20):
    """Lines of the answer the display step could not translate: restating them costs far
    less than the whole answer again, which mostly repeated what was already shown translated."""
    name, other = E.LANG_NAMES.get(target, target), E.LANG_NAMES.get(lang, lang)
    shown = "\n".join("- %s" % l[:300] for l in lines[:most])
    return ("[pure-language] These lines of your last reply were shown to the user in %s, untranslated:\n"
            "%s\nWrite only these lines again, in %s, in the same order and without a heading or "
            "anything else. Do not repeat the rest of the reply. Keep code, commands, paths, proper "
            "nouns and acronyms as they are." % (other, shown, name))


_TOOL_TYPES = {"tool_result", "function_call_output", "custom_tool_call_output", "exec_command_end",
               "mcp_tool_call_end", "patch_apply_end"}


def _texts(node, out):
    if isinstance(node, str):
        out.append(node)
    elif isinstance(node, list):
        for x in node:
            _texts(x, out)
    elif isinstance(node, dict):
        for k in ("content", "output", "text", "stdout", "stderr", "aggregated_output", "result"):
            if k in node:
                _texts(node[k], out)


def _find_tool(node, out):
    if isinstance(node, dict):
        if node.get("type") in _TOOL_TYPES:
            _texts(node, out)
            return
        for v in node.values():
            _find_tool(v, out)
    elif isinstance(node, list):
        for x in node:
            _find_tool(x, out)


def _user_text(node, out):
    """User prompt text in Claude Code and Codex transcript lines (ignoring tool results and assistant text)."""
    if isinstance(node, list):
        for x in node:
            _user_text(x, out)
    elif isinstance(node, dict):
        t = node.get("type")
        if t in _TOOL_TYPES or t == "assistant" or node.get("role") == "assistant":
            return
        if t == "user_message" and isinstance(node.get("message"), str):
            out.append(node["message"])
            return
        if node.get("role") == "user" or (t == "user" and isinstance(node.get("message"), dict)):
            target = node.get("message") if "content" not in node and isinstance(node.get("message"), dict) else node
            content = target.get("content")
            if isinstance(content, str):
                out.append(content)
            elif isinstance(content, list):
                for b in content:
                    if not isinstance(b, dict) or b.get("type") in _TOOL_TYPES:
                        continue
                    if b.get("type") in ("text", "input_text") and isinstance(b.get("text"), str):
                        out.append(b["text"])
            return
        for v in node.values():
            if isinstance(v, (dict, list)):
                _user_text(v, out)


def _turn_lines(path, prompt, tail=4_000_000, strict=False):
    """Transcript lines (JSON) since the user's last prompt; Claude Code and Codex both
    write JSON lines. Best effort: any error -> []. With ``strict``, [] when the prompt is
    not found (the lines would hold earlier turns)."""
    if not path or not os.path.isfile(path):
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(path) - tail))
            lines = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []
    key = (prompt or "").strip()[:200]
    if key:
        escaped = json.dumps(key, ensure_ascii=False)[1:-1]
        for i in range(len(lines) - 1, -1, -1):
            raw = lines[i]
            if key not in raw and escaped not in raw:
                continue
            try:
                texts = []
                _user_text(json.loads(raw), texts)
            except ValueError:
                continue
            if any(key in t for t in texts):
                return lines[i:]
    return [] if strict else lines


def _turn_tool_output(path, prompt, limit=300_000):
    """Tool / command output since the user's last prompt, from the host transcript."""
    out = []
    for line in _turn_lines(path, prompt):
        try:
            _find_tool(json.loads(line), out)
        except ValueError:
            continue
    return "\n".join(out)[-limit:]


def _assistant_text(node, out):
    """Text the model wrote, in Claude Code ({"role": "assistant", "content": [{"type": "text"}]})
    and Codex ({"role": "assistant", "content": [{"type": "output_text"}]}) transcript lines."""
    if isinstance(node, list):
        for x in node:
            _assistant_text(x, out)
    elif isinstance(node, dict):
        if node.get("type") in _TOOL_TYPES:
            return
        if node.get("role") == "assistant":
            content = node.get("content")
            if isinstance(content, str):
                out.append(content)
            elif isinstance(content, list):
                out.extend(b["text"] for b in content if isinstance(b, dict)
                           and b.get("type") in ("text", "output_text") and isinstance(b.get("text"), str))
            return
        for v in node.values():
            if isinstance(v, (dict, list)):
                _assistant_text(v, out)


def _last_note(path, prompt):
    """The newest text the model wrote in this turn (the progress note before the tool call)."""
    for line in reversed(_turn_lines(path, prompt, tail=1_000_000, strict=True)):
        if '"assistant"' not in line:
            continue
        try:
            texts = []
            _assistant_text(json.loads(line), texts)
        except ValueError:
            continue
        text = "\n".join(t for t in texts if t.strip()).strip()
        if text:
            return text
    return ""


def _claim(session, note):
    """True for the first hook to report this note: parallel tool calls each run the hook."""
    key = hashlib.sha1(("%s\0%s" % (session, note)).encode("utf-8")).hexdigest()[:16]
    try:
        os.close(os.open(os.path.join(_data_dir(), "note-%s" % key), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        return True
    except FileExistsError:
        return False


def on_tool(data, codex):
    """PostToolUse: a progress note (the text before a tool call) in another language gets a
    correction next to the tool result. Notes drift after reading tool output, usually English,
    and the turn's rule sits far above by then. Only a wrong note costs tokens: nothing is
    added while notes stay in the answer language.

    When ``artifact_check`` is ``log`` or ``warn``, edited files are also checked for mixed
    scripts (audit log only, or with a non-forcing advisory next to the tool result)."""
    cfg, base = _settings(codex)
    session = data.get("session_id") or "default"
    st = _load(session)
    turn = st.get("turn") or {}
    contexts = []
    if cfg["tool_reminder"] and turn and not turn.get("skip"):
        note = _last_note(data.get("transcript_path"), turn.get("text", ""))
        target = turn["target"]
        if note and E.note_off_language(note, target, frozenset(turn.get("allowed") or [target])):
            if _claim(session, note):
                st["leaked"] = True    # the next turn gets the full rule
                _save(session, st)
                if cfg["log"]:
                    E.write_log(os.path.join(base, "pure-language.log"), session, [("[%s] note" % target, "", note[:60])])
                contexts.append(E.note_feedback(target))
    if cfg["artifact_check"] != "off" and not turn.get("skip"):
        edits = E.extract_artifact_edits(data.get("tool_name") or "", data.get("tool_input"))
        req = E.requested_languages(turn.get("text", "")) if turn else frozenset()
        target = turn.get("target") or cfg["default_language"]
        for path, new_text, old_text in edits:
            ahits = E.check_artifact(new_text, old_text=old_text, path=path, allowed=req)
            if not ahits:
                continue
            if cfg["artifact_check"] == "log" or cfg["log"]:
                E.write_log(os.path.join(base, "pure-language.log"), session,
                            [("[%s] %s" % (path or "artifact", h[0]), h[1], h[2]) for h in ahits])
            if cfg["artifact_check"] == "warn":
                msg = E.artifact_feedback(ahits, path=path, target=target)
                if msg:
                    contexts.append(msg)
    if contexts:
        _emit({"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": "\n\n".join(contexts)}})


def on_stop(data, codex):
    cfg, base = _settings(codex)
    if data.get("stop_hook_active") or cfg["stop_action"] == "off":
        return _emit({}) if codex else None
    session = data.get("session_id") or "default"
    st = _load(session)
    turn = st.get("turn") or {}
    text = data.get("last_assistant_message") or ""
    if not turn or turn.get("skip") or not text:
        return _emit({}) if codex else None
    target = turn["target"]
    shown = not codex and _display_done(session)
    unfixed = _unfixed_in(session, data.get("prompt_id") or "", text) if shown else []
    hits = E.leaks(text, set(turn.get("user", [])), set(turn.get("user_cjk", [])), target=target,
                   allowed=frozenset(turn.get("allowed") or [target]), user_text=turn.get("text", ""),
                   context=_turn_tool_output(data.get("transcript_path"), turn.get("text", "")))
    if not hits:
        return _emit({}) if codex else None
    if shown:
        # The display step already showed the answer fixed: a correction turn would only
        # repeat it. Tighten the rule for the next turn instead; only a reply the display
        # step could not translate at all is asked for again.
        st["leaked"] = True
        _save(session, st)
        if not unfixed:
            return None
        lang = (next((h[1] for h in hits if str(h[0]).startswith("whole")), None)
                or E.detect_language("\n".join(unfixed)) or "en")
        if cfg["log"]:
            E.write_log(os.path.join(base, "pure-language.log"), session,
                        [("[%s] unfixed-lines" % target, str(len(unfixed)), unfixed[0][:60])])
        return _emit({"decision": "block", "reason": _feedback_lines(target, lang, unfixed)})
    if cfg["log"]:
        E.write_log(os.path.join(base, "pure-language.log"), session,
                    [("[%s] %s" % (target, h[0]),) + tuple(h[1:]) for h in hits])
    # Asking the model to correct itself costs a whole extra turn. Do it for a reply in
    # the wrong language or several leaks; for a stray word or two, only tighten the
    # rule for the next turn.
    st["leaked"] = True
    _save(session, st)
    whole = any(str(h[0]).startswith("whole") for h in hits)
    if not whole and len({str(h[1]) for h in hits}) < cfg["stop_min_hits"]:
        return _emit({}) if codex else None
    msg = _feedback(target, hits)
    _emit({"decision": "block", "reason": msg})


# ------------------------------------------------------------------ display (Claude Code)
_FENCE_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_REWRITE_TAIL = (" A tool, command or library name in plain text: describe it in %s and add the name once "
                 "right after it in parentheses and backticks, e.g. Rust 정적 검사(`clippy`).")
_SHAPE = "reply not in the expected shape"
_RETRY_LINES = 12                     # lines sent again one by one after a miscounted reply
_TRIP_AFTER, _PAUSE = 2, 120          # model rewrites pause for 2 minutes after two failures in a row


def _display_file(session):
    return os.path.join(_data_dir(), "display-%s.json" % _session_key(session))


def _display_load(session):
    try:
        with open(_display_file(session), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def _display_save(session, ds):
    _store(_display_file(session), ds)


def _session_key(session):
    return hashlib.sha1((session or "default").encode("utf-8")).hexdigest()[:16]


def _pending_start(session):
    """A marker file for one batch whose rewrite is running. Claude Code runs the display
    hooks of an answer's batches side by side, so one shared "pending" field in the state
    file was cleared by the first batch to finish and Stop stopped waiting too early."""
    path = os.path.join(_data_dir(), "pending-%s-%d-%d" % (_session_key(session), os.getpid(), threading.get_ident()))
    try:
        with open(path, "w"):
            pass
        return path
    except OSError:
        return None


def _pending_end(path):
    if path:
        try:
            os.remove(path)
        except OSError:
            pass


def _pending_running(session, wait):
    """Batches of this session still being rewritten (a marker older than ``wait`` is a
    process that was stopped: taken as failed)."""
    prefix, now, n = "pending-%s-" % _session_key(session), time.time(), 0
    try:
        names = os.listdir(_data_dir())
    except OSError:
        return 0
    for name in names:
        if name.startswith(prefix):
            try:
                if now - os.path.getmtime(os.path.join(_data_dir(), name)) < wait:
                    n += 1
            except OSError:
                pass
    return n


def _pending_sweep(session, age=300):
    """Remove markers a stopped process left behind."""
    prefix, now = "pending-%s-" % _session_key(session), time.time()
    try:
        names = os.listdir(_data_dir())
    except OSError:
        return
    for name in names:
        path = os.path.join(_data_dir(), name)
        try:
            if name.startswith(prefix) and now - os.path.getmtime(path) > age:
                os.remove(path)
        except OSError:
            pass


def _display_done(session, wait=45.0):
    """True when this session's host shows answers through the display step and no batch is
    still being rewritten."""
    if not _display_load(session).get("seen"):
        return False
    end = time.time() + wait
    while _pending_running(session, wait) and time.time() < end:
        time.sleep(0.2)
    return not _pending_running(session, wait)


def _unfixed_file(session):
    return os.path.join(_data_dir(), "unfixed-%s.jsonl" % _session_key(session))


def _unfixed_add(session, prompt_id, lines):
    """Note lines the display step showed untranslated. Appended, one write per batch:
    batches run side by side, and a shared list in the state file lost entries."""
    if not lines:
        return
    try:
        with open(_unfixed_file(session), "a", encoding="utf-8") as fh:
            fh.write("".join(json.dumps({"prompt": prompt_id, "line": l}, ensure_ascii=False) + "\n" for l in lines))
    except OSError:
        pass


def _unfixed_in(session, prompt_id, reply):
    """The lines noted for this turn that are in ``reply``: a progress note that stayed
    untranslated is not the answer, and asking for the answer again only repeated it."""
    try:
        with open(_unfixed_file(session), encoding="utf-8") as fh:
            rows = [json.loads(l) for l in fh if l.strip()]
    except (OSError, ValueError):
        return []
    lines = [r.get("line", "") for r in rows if r.get("prompt") == prompt_id]
    return list(dict.fromkeys(l for l in lines if l and l in reply))


def _unfixed_clear(session):
    try:
        os.remove(_unfixed_file(session))
    except OSError:
        pass


def _fence_after(text, fence):
    """The code fence still open after ``text`` ("" when none), given the one open before it."""
    for line in text.splitlines():
        m = _FENCE_RE.match(line)
        if not m:
            continue
        mark = m.group(1)
        if not fence:
            fence = mark
        elif mark[0] == fence[0] and len(mark) >= len(fence) and not line.strip()[len(mark):].strip():
            fence = ""
    return fence


def _claude_rewriter(cfg, ds, session, base=None, outcome=None):
    """The engine's rewriter, through the user's own ``claude`` (their login and quota):
    a small model with no tools, no settings (so no hooks) and no saved session."""
    exe = os.environ.get("CLAUDE_CODE_EXECPATH") or shutil.which("claude")
    if not cfg["rewrite"] or not exe or time.time() < ds.get("paused_until", 0):
        return None
    log_path = os.path.join(base, "pure-language.log") if cfg["log"] and base else None

    env = dict(os.environ, PURE_LANGUAGE_NESTED="1")

    def call(lines, target, allowed, sample):
        """One model call: (lines, None) or (None, why it failed)."""
        name = E.LANG_NAMES.get(target, target)
        system = E.rewrite_instructions(target, allowed, sample, lines) + _REWRITE_TAIL % name
        try:
            p = subprocess.run([exe, "-p", "--model", cfg["rewrite_model"] or "haiku", "--setting-sources", "",
                                "--no-session-persistence", "--strict-mcp-config", "--disable-slash-commands",
                                "--tools", "", "--output-format", "json", "--json-schema", json.dumps(E.REWRITE_SCHEMA),
                                "--system-prompt", system],
                               input=E.number_lines(lines).encode("utf-8"), capture_output=True,
                               timeout=cfg["timeout"], env=env)
        except subprocess.TimeoutExpired:
            return None, "timeout %ds" % cfg["timeout"]
        except (OSError, subprocess.SubprocessError) as exc:
            return None, "start: %s" % exc
        try:
            out = json.loads(p.stdout.decode("utf-8", "replace"))
        except ValueError:
            return None, "exit %s: %s" % (p.returncode, p.stderr.decode("utf-8", "replace").strip()[:80])
        if not isinstance(out, dict) or out.get("is_error"):
            return None, "error: %s" % str(out.get("result") if isinstance(out, dict) else out)[:80]
        got = E.parse_rewrite(out.get("structured_output"), len(lines))
        return (got, None) if got is not None else (None, _SHAPE)

    def call_all(parts, target, allowed, sample):
        if len(parts) == 1:
            return [call(parts[0], target, allowed, sample)]
        results = [None] * len(parts)

        def run(k):
            results[k] = call(parts[k], target, allowed, sample)
        threads = [threading.Thread(target=run, args=(k,), daemon=True) for k in range(len(parts))]
        for t in threads:
            t.start()
        for t in threads:
            t.join(cfg["timeout"] + 5)
        return [r or (None, "timeout %ds" % cfg["timeout"]) for r in results]

    def rewrite(lines, target, allowed, sample):
        # A long batch (a whole reply in another language) in one call can outlast the
        # deadline: small chunks run side by side, and each one that answers is kept.
        started = time.time()
        chunks = _chunks(lines)
        results = call_all(chunks, target, allowed, sample)
        # A reply with the wrong number of lines comes back in seconds: while there is time,
        # that chunk is sent again one line per call (a single line cannot be miscounted).
        again = [k for k, r in enumerate(results) if r[1] == _SHAPE]
        if again and time.time() - started < cfg["timeout"] / 2.0:
            singles = [[l] for k in again for l in chunks[k]][:_RETRY_LINES]
            done = iter(call_all(singles, target, allowed, sample))
            left = len(singles)
            for k in again:
                got, answered = [], False
                for l in chunks[k]:
                    g = next(done, (None, None))[0] if left > 0 else None
                    left -= 1
                    answered = answered or g is not None
                    got.extend(g if g is not None else [l])
                if answered:
                    results[k] = (got, None)
            if log_path:
                E.write_log(log_path, session, [("[%s] rewrite-retried" % target, "%d lines" % len(singles),
                                                 "%d/%d chunks answered" % (sum(results[k][1] is None for k in again), len(again)))])
        why = [r[1] for r in results if r[0] is None]
        if why and log_path:
            E.write_log(log_path, session, [("[%s] rewrite-failed" % target, "%d/%d" % (len(why), len(results)), w)
                                            for w in dict.fromkeys(why)])
        if len(why) == len(results):
            if outcome is not None:
                outcome["failed"] = True
            else:
                ds["fails"] = ds.get("fails", 0) + 1
                if ds["fails"] >= _TRIP_AFTER:
                    ds["fails"], ds["paused_until"] = 0, time.time() + _PAUSE
            raise RuntimeError("model rewrite failed: %s" % why[0])
        if outcome is not None:
            outcome["ok"] = True
        else:
            ds["fails"] = 0
        # a chunk that did not answer keeps its lines as written
        return [l for (got, _), part in zip(results, chunks) for l in (got if got is not None else part)]
    return rewrite


def _display_save_breaker(session, fallback, outcome):
    """Merge breaker outcome onto the latest display state so concurrent batches do not
    clobber each other's ``fence``, ``acc``, or ``message``."""
    if "failed" not in outcome and "ok" not in outcome:
        return
    latest = _display_load(session) or dict(fallback)
    if outcome.get("failed"):
        latest["fails"] = latest.get("fails", 0) + 1
        if latest["fails"] >= _TRIP_AFTER:
            latest["fails"], latest["paused_until"] = 0, time.time() + _PAUSE
    else:
        latest["fails"] = 0
    _display_save(session, latest)


def _chunks(lines, size=4, most=6):
    """Split the lines of one rewrite into at most ``most`` chunks of ``size`` or more lines."""
    n = len(lines)
    if n <= size:
        return [list(lines)]
    size = max(size, -(-n // most))
    return [list(lines[i:i + size]) for i in range(0, n, size)]


def on_display(data, codex):
    """MessageDisplay: Claude Code shows each batch of finished lines of an answer or a
    progress note only after this returns. Lines that leak are rewritten (model first,
    word tables and Hanja readings as the fallback) and shown in place of the original;
    clean lines pass at once. The transcript and what the model sees keep the original."""
    delta = data.get("delta")
    if not isinstance(delta, str) or not delta.strip():
        return
    cfg, base = _settings(codex)
    session = data.get("session_id") or "default"
    ds = _display_load(session)
    ds["seen"] = True
    mid = data.get("message_id") or ""
    if ds.get("message") != mid:
        ds["message"], ds["fence"], ds["acc"] = mid, "", ""
    fence = ds.get("fence", "")
    ds["fence"] = _fence_after(delta, fence)
    # the message so far: a batch is a few lines, too short alone to tell a reply written in
    # another language from a quoted line
    ds["acc"] = (ds.get("acc", "") + delta)[-6000:]
    turn = _load(session).get("turn") or {}
    if not turn or turn.get("skip"):
        return _display_save(session, ds)
    target = turn["target"]
    kw = dict(target=target, allowed=frozenset(turn.get("allowed") or [target]), user_text=turn.get("text", ""))
    user, user_cjk = set(turn.get("user", [])), set(turn.get("user_cjk", []))
    head = fence + "\n" if fence else ""      # a batch inside an open code block stays code
    text = head + delta
    lang = E.wrong_language(ds["acc"], target, kw["allowed"], min_letters=12)
    if lang:
        return _display_whole(data, cfg, base, session, ds, text, head, delta, lang, kw)
    check_foreign = cfg["rewrite"] and cfg["local_fix"] != "first"
    if not E.leaks(text, user, user_cjk, **kw) and not (check_foreign and E.has_foreign_sentence(text, **kw)):
        return _display_save(session, ds)
    context = _turn_tool_output(data.get("transcript_path"), turn.get("text", ""))
    if (not E.leaks(text, user, user_cjk, context=context, **kw)
            and not (check_foreign and E.has_foreign_sentence(text, context=context, **kw))):
        return _display_save(session, ds)
    _display_save(session, ds)
    marker = _pending_start(session)
    outcome = {}
    try:
        fixed, hits = E.clean(text, user, user_cjk, rewriter=_claude_rewriter(cfg, ds, session, base, outcome),
                              max_lines=cfg["max_lines"], context=context, local_first=cfg["local_fix"] == "first",
                              mark=cfg["mark"], retry_within=float(cfg["timeout"]), **kw)
    finally:
        _display_save_breaker(session, ds, outcome)
        _pending_end(marker)
    _display_emit(cfg, base, session, target, head, delta, fixed, hits)


def _display_whole(data, cfg, base, session, ds, text, head, delta, lang, kw):
    """A message written in another language altogether: every prose line of the batch is
    rewritten. The lines shown as written are noted for Stop, which asks for those lines only
    and only when they are in the final answer."""
    _display_save(session, ds)
    marker = _pending_start(session)
    hits = []
    fixed = text
    outcome = {}
    try:
        fixed = E._whole_rewrite(text, kw["target"], kw["allowed"], kw["user_text"],
                                 _claude_rewriter(cfg, ds, session, base, outcome), lang, hits,
                                 limit=max(60, int(cfg["max_lines"])))
    finally:
        before, after = text.split("\n"), fixed.split("\n")
        left = [before[i].strip() for i in E._whole_lines(before, kw["target"], lang)
                if i < len(after) and after[i] == before[i] and before[i].strip()
                and not (head and i == 0)]
        _unfixed_add(session, data.get("prompt_id") or "", left)
        _display_save_breaker(session, ds, outcome)
        _pending_end(marker)
    _display_emit(cfg, base, session, kw["target"], head, delta, fixed, hits)


def _display_emit(cfg, base, session, target, head, delta, fixed, hits):
    fixed = fixed[len(head):] if head and fixed.startswith(head) else fixed
    tail = delta[len(delta.rstrip("\r\n")):]
    fixed = fixed.rstrip("\r\n") + tail
    if hits:
        st = _load(session)
        st["leaked"] = True       # the next turn gets the full rule
        _save(session, st)
        if cfg["log"]:
            E.write_log(os.path.join(base, "pure-language.log"), session,
                        [("[%s] display-%s" % (target, h[0]),) + tuple(h[1:]) for h in hits])
    if fixed != delta:
        _emit({"hookSpecificOutput": {"hookEventName": "MessageDisplay", "displayContent": fixed}})


def main():
    event = sys.argv[1] if len(sys.argv) > 1 else ""
    if os.environ.get("PURE_LANGUAGE_NESTED"):
        return 0          # the rewrite call's own session: nothing to check
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        data = json.loads(raw) if raw.strip() else {}
    except ValueError:
        data = {}
    codex = _is_codex(data)
    try:
        if event == "prompt":
            on_prompt(data, codex)
        elif event == "stop":
            on_stop(data, codex)
        elif event == "tool":
            on_tool(data, codex)
        elif event == "display":
            on_display(data, codex)
        elif event == "session":
            on_session(data, codex)
    except Exception as exc:  # never break the host
        sys.stderr.write("pure-language: %s\n" % exc)
        if event == "stop" and codex:
            _emit({})
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
