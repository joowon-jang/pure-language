"""pure-language for Hermes Agent: keep every answer in one language.

The target language comes from an explicit command in the user's message, else the
language the user wrote in, else ``default_language``. ``pre_llm_call`` injects a
short guard in that language; ``transform_llm_output`` cleans the final answer
before it is stored and delivered. Lines the local rules cannot fix are rewritten
in one bounded call through ``ctx.llm`` on the plugin's own auxiliary slot
``pure_language_rewrite`` (defaults to the user's main model).

Settings: ``$HERMES_HOME/pure-language.json`` (see README). Optional log:
``$HERMES_HOME/logs/pure-language.log`` (off by default; snippets only).
"""

import contextvars
import logging
import os
import re
import threading
import time

from .engine import core as E
from .engine import settings as S

log = logging.getLogger(__name__)
_TASK = "pure_language_rewrite"


def _hermes_home():
    """The active profile's home, resolved when a hook runs: one gateway process can
    serve several profiles, so an import-time read would pin the launching one."""
    try:
        from hermes_constants import get_hermes_home
        home = get_hermes_home()
        if home:
            return str(home)
    except Exception:
        pass
    home = os.environ.get("HERMES_HOME")
    if home:
        return home
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        return os.path.join(os.environ["LOCALAPPDATA"], "hermes")
    return os.path.join(os.path.expanduser("~"), ".hermes")


_LOCK = threading.Lock()


class _Settings:
    """Settings of the active profile (``<home>/pure-language.json`` and Hermes plugin
    settings), reloaded when the home, file, or context changes. Values assigned here
    (tests) override the files."""

    def __init__(self):
        self._cache = {}       # path -> (cache_key, cfg)
        self._override = {}

    def _current(self):
        home = _hermes_home()
        path = os.path.join(home, "pure-language.json")
        cfg_path = os.path.join(home, "config.yaml")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        try:
            cfg_mtime = os.path.getmtime(cfg_path)
        except OSError:
            cfg_mtime = None
        with _LOCK:
            ctx = _CTX
            getter = getattr(ctx, "get_config", None)
            ctx_id = id(ctx) if callable(getter) else 0
            can_cache = (not ctx_id) or (cfg_mtime is not None)
            cache_key = (mtime, cfg_mtime, ctx_id)
            if can_cache:
                hit = self._cache.get(path)
                if hit is not None and hit[0] == cache_key:
                    return hit[1]
        inline = {}
        if callable(getter):
            for k in S.DEFAULTS:
                try:
                    v = getter(k, None)
                except Exception:
                    v = None
                if v is not None:
                    inline[k] = v
        loaded = S.load([path], inline=inline or None)
        if can_cache:
            with _LOCK:
                if len(self._cache) > 32:
                    self._cache.clear()
                self._cache[path] = (cache_key, loaded)
        return loaded

    def __getitem__(self, key):
        with _LOCK:
            if key in self._override:
                return self._override[key]
        return self._current()[key]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default

    def __setitem__(self, key, value):
        with _LOCK:
            self._override[key] = value


_CFG = _Settings()

_CTX = None
_TASK_OK = False
_MEMO = {}       # sticky / last language per session
_STATE = {}      # per-turn state recorded by pre_llm_call
_TOOLS = {}      # tool / command output of the running turn (the answer may quote it)
_TOOL_MAX = 200_000


def _log_path():
    return os.path.join(_hermes_home(), "logs", "pure-language.log") if _CFG["log"] else None


# Model rewrites pause after repeated failures (``until``: seconds since epoch). One gateway
# serves every session and profile, and a local model shares its GPU with them: one slow
# call is usually a busy moment, not a dead route, so only a second failure in a row
# pauses, and only for two minutes.
_BREAKER = {"until": 0.0, "fails": 0}
_PAUSE = 120
_TRIP_AFTER = 2
# The rewrite is a short format-preserving edit. A reasoning model left at its default
# effort thinks first (local Qwen at xhigh: 77 s and 3,745 thinking tokens for one line), so
# the bounded call never returned text. Users can still set the effort on the slot.
_TASK_DEFAULTS = {"reasoning_effort": "none"}


def _rewriter(lines, target, allowed, sample):
    """Bounded model rewrite. Hermes cancels a hook that runs past 30 s and then skips
    it for 60 s, which would deliver the raw answer with no fix at all. So the call
    gets a hard deadline in a worker thread; after two failures or timeouts in a row
    model rewrites pause for two minutes (local fixes and marks still apply)."""
    with _LOCK:
        ctx = _CTX
        has_llm = bool(ctx is not None and getattr(ctx, "llm", None))
        paused_until = _BREAKER["until"]
    if not has_llm or time.time() < paused_until:
        return None
    budget = min(20, max(5, _CFG["timeout"]))
    box = {}

    def work():
        try:
            box["v"] = _call_model(lines, target, allowed, sample)
        except Exception as exc:  # reported below
            box["e"] = exc
    ctx_copy = contextvars.copy_context()
    th = threading.Thread(target=ctx_copy.run, args=(work,), name="pure-language-rewrite", daemon=True)
    th.start()
    th.join(budget)
    if th.is_alive() or "e" in box:
        with _LOCK:
            _BREAKER["fails"] += 1
            tripped = _BREAKER["fails"] >= _TRIP_AFTER
            if tripped:
                _BREAKER["until"] = time.time() + _PAUSE
        reason = "timed out after %ds" % budget if th.is_alive() else "failed: %s" % box["e"]
        if tripped:
            log.warning("pure-language: rewrite %s; model rewrites paused for %d s", reason, _PAUSE)
        else:
            log.warning("pure-language: rewrite %s; will try again on the next answer", reason)
        return None
    with _LOCK:
        _BREAKER["fails"] = 0
    return box.get("v")


def _call_model(lines, target, allowed, sample):
    with _LOCK:
        ctx = _CTX
        task_ok = _TASK_OK
    llm = getattr(ctx, "llm", None) if ctx is not None else None
    if llm is None:
        return None
    kwargs = {"task": _TASK} if task_ok else {}
    result = llm.complete_structured(
        instructions=E.rewrite_instructions(target, allowed, sample, lines),
        input=[{"type": "text", "text": E.number_lines(lines)}],
        json_schema=E.REWRITE_SCHEMA,
        schema_name="pure_language.lines",
        purpose="pure-language.rewrite",
        temperature=0.0,
        max_tokens=E.rewrite_max_tokens(lines),
        # a whole answer in the wrong language means many lines: allow more time (host cap 30 s)
        timeout=min(20, max(5, _CFG["timeout"])),
        **kwargs,
    )
    return E.parse_rewrite(getattr(result, "parsed", None), len(lines))


def _on_pre_llm(session_id="", user_message="", turn_id=None, **kwargs):
    key = session_id or "default"
    msg = user_message or ""
    default_lang = _CFG["default_language"]
    clean_msg = E.strip_host_notes(msg)
    footer = E._HOST_FOOTER_RE.search(msg)
    # attached files and the channel history above the message: the answer may quote them
    attached = ((msg[footer.start():] if footer else "") + "\n" + E.channel_context(msg)).strip()[:_TOOL_MAX]
    new_words = [w.lower() for w in re.findall(r"[A-Za-z]{2,}", clean_msg)]
    new_cjk = set(E._CJK_RE.findall(clean_msg)) | set(E._HANGUL_RUN.findall(clean_msg))
    req_langs = E.requested_languages(msg)
    with _LOCK:
        target, allowed, skip = E.resolve_turn(_MEMO, key, msg, default=default_lang)
        # words the user typed in their own sentences anywhere in this session (gufo, product
        # names) are theirs to use; a pasted log or code block lends its words to this turn only
        seen = _MEMO.setdefault("user_words", {})
        words = seen.setdefault(key, set())
        turn_words = words | set(new_words)
        if len(words) < 2000:
            for w in E.own_words(clean_msg):
                words.add(w)
                if len(words) >= 2000:
                    break
        if len(seen) > 200:
            for k in list(seen)[:-100]:
                seen.pop(k, None)
        st = {
            "skip": skip, "target": target, "allowed": allowed,
            "text": clean_msg[:4000], "attached": attached, "at": time.time(),
            "user": turn_words, "user_cjk": new_cjk,
        }
        # progress notes of earlier turns in the wrong language: the model copies its own habit
        st["note_leak"] = not skip and _history_notes_off(kwargs.get("conversation_history"), target, allowed)
        _STATE[("turn", turn_id) if turn_id else ("session", key)] = st
        if len(_STATE) > 200:
            for k in list(_STATE)[:-100]:
                _STATE.pop(k, None)
        # the long rule text only on the turn after a leak; a one-line reminder otherwise
        leaked_map = _MEMO.setdefault("leaked", {})
        full = leaked_map.pop(key, False) or st["note_leak"]
        if len(leaked_map) > 200:
            for k in list(leaked_map)[:-100]:
                leaked_map.pop(k, None)
    return None if skip else E.guard_for(target, frozenset({target} | req_langs), full=full)


def _on_post_tool(tool_name="", result=None, session_id="", turn_id=None, **kwargs):
    """Remember this turn's tool output so quoting it word for word is not a leak,
    and optionally inspect edited files when ``artifact_check`` is enabled."""
    key = ("turn", turn_id) if turn_id else ("session", session_id or "default")
    if result is not None:
        text = result if isinstance(result, str) else str(result)
        with _LOCK:
            buf = _TOOLS.get(key, "")
            if len(buf) < _TOOL_MAX:
                _TOOLS[key] = (buf + "\n" + text)[:_TOOL_MAX]
            if len(_TOOLS) > 50:
                for k in list(_TOOLS)[:-25]:
                    _TOOLS.pop(k, None)
    mode = _CFG["artifact_check"]
    if mode != "off":
        tool_input = (kwargs.get("tool_input") or kwargs.get("args")
                      or kwargs.get("arguments") or kwargs.get("params"))
        if tool_input is not None:
            default_lang = _CFG["default_language"]
            do_log = _CFG["log"]
            with _LOCK:
                st = _peek_state_locked(session_id, turn_id)
                skip = bool(st and st["skip"])
                st_text = st["text"] if st else ""
                target = st["target"] if st else default_lang
            if not skip:
                req = E.requested_languages(st_text) if st_text else frozenset()
                edits = E.extract_artifact_edits(tool_name or "", tool_input)
                notes = []
                for path, new_text, old_text in edits:
                    ahits = E.check_artifact(new_text, old_text=old_text, path=path, allowed=req)
                    if not ahits:
                        continue
                    if mode == "log" or do_log:
                        log_file = _log_path() or os.path.join(_hermes_home(), "logs", "pure-language.log")
                        E.write_log(log_file, session_id,
                                    [("[%s] %s" % (path or "artifact", h[0]), h[1], h[2]) for h in ahits])
                    if mode == "warn":
                        msg = E.artifact_feedback(ahits, path=path, target=target)
                        if msg:
                            notes.append(msg)
                if notes and st is not None:
                    with _LOCK:
                        st.setdefault("artifact_notes", []).extend(notes)
    return None


def _peek_state_locked(session_id, turn_id):
    if turn_id and ("turn", turn_id) in _STATE:
        return _STATE[("turn", turn_id)]
    st = _STATE.get(("session", session_id or "default"))
    return st if st is not None and time.time() - st["at"] < 1800 else None


def _peek_state(session_id, turn_id):
    with _LOCK:
        return _peek_state_locked(session_id, turn_id)


_OTHER_SCRIPT_RE = re.compile(r"[^\x00-\u024F\u1E00-\u1EFF\u2000-\u2BFF\uFE00-\uFE0F\uFF00-\uFFEF]")


def _history_notes_off(history, target, allowed, look_back=12):
    """True when one of the recent progress notes (assistant text beside a tool call) is in
    another language."""
    if not isinstance(history, list):
        return False
    seen = 0
    for msg in reversed(history):
        if not isinstance(msg, dict) or msg.get("role") != "assistant" or not msg.get("tool_calls"):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            content = " ".join(p.get("text", "") for p in content if isinstance(p, dict))
        if isinstance(content, str) and content.strip():
            if E.note_off_language(content, target, allowed):
                return True
            seen += 1
            if seen >= look_back:
                break
    return False


def _on_interim(text="", session_id="", turn_id="", **kwargs):
    """A progress note came out; flag it when it is in the wrong language so the next tool
    result carries a correction."""
    if not _CFG["tool_reminder"] or not isinstance(text, str):
        return None
    with _LOCK:
        st = _peek_state_locked(session_id, turn_id or None)
        if not st or st["skip"]:
            return None
        target, allowed = st["target"], st["allowed"]
    if E.note_off_language(text, target, allowed):
        with _LOCK:
            st["note_leak"] = True
            st["note_fix"] = True   # the next tool result says so explicitly
            _MEMO.setdefault("leaked", {})[session_id or "default"] = True
    return None


_INTERIM_HOOK = "transform_interim_message"


def _on_interim_transform(text="", session_id="", turn_id="", **kwargs):
    """Held turns only (``hold_stream``): Hermes shows a progress note after this returns. A note in
    the wrong language is cleaned like a final answer (model rewrite, then local rules); one still
    in another language afterwards is dropped ("") rather than shown."""
    if not isinstance(text, str) or not text.strip():
        return None
    tool_key = ("turn", turn_id) if turn_id else ("session", session_id or "default")
    with _LOCK:
        st = _peek_state_locked(session_id, turn_id or None)
        if not st or st["skip"]:
            return None
        target = st["target"]
        allowed = st["allowed"] or frozenset({target})
        user_words = set(st["user"])
        user_cjk = set(st["user_cjk"])
        user_text = st["text"]
        attached = st.get("attached", "")
        tools = _TOOLS.get(tool_key, "")
    ctx_str = (attached + "\n" + tools).strip()
    rewrite = _CFG["rewrite"]
    max_lines = _CFG["max_lines"]
    local_first = _CFG.get("local_fix") == "first"
    try:
        fixed, hits = E.clean(text, user_words, user_cjk, target=target, allowed=allowed,
                              user_text=user_text, rewriter=_rewriter if rewrite else None,
                              max_lines=max_lines, context=ctx_str,
                              local_first=local_first, mark=False)
        if E.note_off_language(fixed, target, allowed):
            whole = _rewriter([fixed.replace("\n", " ")], target, allowed, user_text) if rewrite else None
            fixed = whole[0].strip() if whole and isinstance(whole[0], str) else fixed
    except Exception:
        log.warning("pure-language: progress-note cleaner failed", exc_info=True)
        return ""
    if E.note_off_language(fixed, target, allowed):
        E.write_log(_log_path(), session_id, [("[%s] note-dropped" % target, "", text[:60])])
        return ""
    if fixed == text:
        return None
    E.write_log(_log_path(), session_id, [("[%s] note-%s" % (target, h[0]),) + tuple(h[1:]) for h in hits]
                or [("[%s] note-rewritten" % target, text[:60], fixed[:60])])
    return fixed


def _on_tool_result(tool_name="", result=None, session_id="", turn_id=None, **kwargs):
    """Remind the model of the answer language right after each tool result, and
    deliver any pending artifact advisories from ``_on_post_tool``.

    Progress notes between tool calls are written right after the model reads tool output
    (usually English), which is when it drifts; the turn's guard sits far above by then."""
    if not isinstance(result, str) or not result.strip():
        return None
    remind = _CFG["tool_reminder"]
    with _LOCK:
        st = _peek_state_locked(session_id, turn_id)
        artifact_notes = st.pop("artifact_notes", []) if st else []
        if not remind or not st or st["skip"]:
            return None if not artifact_notes else result.rstrip() + "\n\n" + "\n\n".join(artifact_notes)
        target = st["target"]
        if target == "en" and not _OTHER_SCRIPT_RE.search(result):
            return None if not artifact_notes else result.rstrip() + "\n\n" + "\n\n".join(artifact_notes)
        st_text = st["text"]
        if st.pop("note_fix", False):
            st["note_told"] = True
            mode = "fix"
        elif st.get("note_leak") and not st.get("note_told"):
            st["note_told"] = True   # earlier turns' notes, not this one
            mode = "earlier"
        else:
            mode = "guard"
    if mode == "fix":
        rule = E.note_feedback(target)
    elif mode == "earlier":
        rule = E.note_feedback(target, earlier=True)
    else:
        rule = E.guard_for(target, frozenset({target} | E.requested_languages(st_text)), full=False)
    parts = [p for p in (*artifact_notes, rule) if p]
    return result if not parts else result.rstrip() + "\n\n" + "\n\n".join(parts)


# ------------------------------------------------- progress notes the model sees again
_NOTE_CACHE = {}       # (target, allowed_tuple, note) -> rewritten note
_NOTE_BATCH = 8        # most notes rewritten per request (newest first)


def _note_slots(items):
    """(holder, key, text) for the text of each assistant message that came with a tool call,
    in the three request shapes: chat ``messages``, Anthropic ``messages`` (content blocks)
    and Responses ``input`` (message item followed by a function_call item)."""
    slots = []
    for n, msg in enumerate(items):
        if not isinstance(msg, dict) or msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        blocks = content if isinstance(content, list) else []
        with_tool = bool(msg.get("tool_calls")) or any(
            isinstance(b, dict) and b.get("type") in ("tool_use", "function_call") for b in blocks)
        nxt = items[n + 1] if n + 1 < len(items) else None
        with_tool = with_tool or (isinstance(nxt, dict) and nxt.get("type") == "function_call")
        if not with_tool:
            continue
        if isinstance(content, str):
            slots.append((msg, "content", content))
        for b in blocks:
            if isinstance(b, dict) and b.get("type") in ("text", "output_text") and isinstance(b.get("text"), str):
                slots.append((b, "text", b["text"]))
    return slots


def _on_llm_request(request=None, session_id="", turn_id="", **kwargs):
    """Show the model its earlier progress notes in the answer language. A note written in
    another language stays in the context and the model keeps copying it; the stored
    transcript is left as it was."""
    if not _CFG["tool_reminder"] or not isinstance(request, dict):
        return None
    with _LOCK:
        st = _peek_state_locked(session_id, turn_id or None)
        if not st or st["skip"]:
            return None
        target, allowed, st_text = st["target"], st["allowed"], st["text"]
    items = request.get("messages") if isinstance(request.get("messages"), list) else request.get("input")
    if not isinstance(items, list):
        return None
    bad = [(h, k, t) for h, k, t in _note_slots(items) if t.strip() and E.note_off_language(t, target, allowed)]
    if not bad:
        return None
    allowed_key = tuple(sorted(allowed))
    with _LOCK:
        todo = []
        for _, _, t in reversed(bad):
            if (target, allowed_key, t) not in _NOTE_CACHE and t not in todo:
                todo.append(t)
            if len(todo) >= _NOTE_BATCH:
                break
    if todo and _CFG["rewrite"]:
        got = _rewriter([t.replace("\n", " ") for t in todo], target, allowed, st_text) or []
        good = [(t, g.strip()) for t, g in zip(todo, got)
                if isinstance(g, str) and g.strip() and not E.note_off_language(g, target, allowed)]
        if good:
            with _LOCK:
                for t, g in good:
                    if len(_NOTE_CACHE) > 2000:
                        _NOTE_CACHE.pop(next(iter(_NOTE_CACHE)))
                    _NOTE_CACHE[(target, allowed_key, t)] = g
    with _LOCK:
        candidates = [(holder, key, _NOTE_CACHE.get((target, allowed_key, t))) for holder, key, t in bad]
    changed = 0
    for holder, key, fixed in candidates:
        if fixed and not E.note_off_language(fixed, target, allowed):
            holder[key] = fixed
            changed += 1
    if not changed:
        return None
    return {"request": request, "source": "pure-language",
            "reason": "%d progress note(s) shown in %s" % (changed, target)}


def _take_state_locked(session_id, turn_id):
    if turn_id:
        return _STATE.pop(("turn", turn_id), None)
    st = _STATE.pop(("session", session_id or "default"), None)
    return st if st is not None and time.time() - st["at"] < 1800 else None


def _take_state(session_id, turn_id):
    """Only the turn that ran pre_llm_call is cleaned. Background agents sharing the
    session (memory/skill review forks, compression) fire no pre_llm_call for their
    own turn, so their output is left alone."""
    with _LOCK:
        return _take_state_locked(session_id, turn_id)


def _on_transform(response_text="", session_id="", turn_id=None, **kwargs):
    tool_key = ("turn", turn_id) if turn_id else ("session", session_id or "default")
    with _LOCK:
        st = _take_state_locked(session_id, turn_id)
        tools = _TOOLS.pop(tool_key, "")
    if st is None or st["skip"] or not response_text:
        return None
    ctx_str = (st.get("attached", "") + "\n" + tools).strip()
    try:
        text, hits = E.clean(response_text, st["user"], st["user_cjk"], target=st["target"],
                             allowed=st["allowed"] or frozenset({st["target"]}), user_text=st["text"],
                             rewriter=_rewriter if _CFG["rewrite"] else None,
                             max_lines=_CFG["max_lines"], context=ctx_str,
                             local_first=_CFG.get("local_fix") == "first", mark=bool(_CFG.get("mark")))
    except Exception:  # never lose the answer because of the cleaner
        log.warning("pure-language: cleaner failed", exc_info=True)
        return None
    if any(not str(x[0]).startswith("rewritten") for x in hits):
        with _LOCK:
            leaked = _MEMO.setdefault("leaked", {})
            leaked[session_id or "default"] = True
            if len(leaked) > 200:
                for k in list(leaked)[:-100]:
                    leaked.pop(k, None)
    # leaks that stayed (the model could not fix them) are logged too, though nothing changed
    E.write_log(_log_path(), session_id, [("[%s] %s" % (st["target"], h[0]),) + tuple(h[1:]) for h in hits])
    if text == response_text:
        return None
    log.info("pure-language: %d fix(es) in final answer (target=%s)", len(hits), st["target"])
    return text


def register(ctx):
    global _CTX, _TASK_OK
    with _LOCK:
        _CTX = ctx
        _TASK_OK = False
    try:
        try:
            ctx.register_auxiliary_task(
                _TASK, display_name="Language rewrite",
                description="pure-language: rewrite only the lines that mix in another language",
                defaults=dict(_TASK_DEFAULTS))
        except TypeError:  # hosts whose register_auxiliary_task has no ``defaults``
            ctx.register_auxiliary_task(
                _TASK, display_name="Language rewrite",
                description="pure-language: rewrite only the lines that mix in another language")
        with _LOCK:
            _TASK_OK = True
    except Exception as exc:  # older hosts without auxiliary tasks
        log.info("pure-language: auxiliary task not registered: %s", exc)
    ctx.register_hook("pre_llm_call", _on_pre_llm)
    ctx.register_hook("post_tool_call", _on_post_tool)
    ctx.register_hook("transform_tool_result", _on_tool_result)
    ctx.register_hook("on_interim_message", _on_interim)
    if hasattr(ctx, "register_middleware"):
        ctx.register_middleware("llm_request", _on_llm_request)
    if _CFG["hold_stream"]:
        ctx.register_hook("transform_llm_output", _on_transform, hold_stream=True)
        # Held turns show progress notes only through this hook. A Hermes without it logs one
        # "unknown hook" warning and keeps dropping held notes.
        ctx.register_hook(_INTERIM_HOOK, _on_interim_transform)
    else:
        ctx.register_hook("transform_llm_output", _on_transform)
