# Changelog

## 0.3.12

Core engines (`engine/core.py`, `js/engine.mjs`): `_instruction_language` / `instructionLanguage` now ignores fenced and indented code blocks; `_short_latin` / `shortLatin` reads cleaned prose so blank lines inside quotes or code blocks no longer break it; one-off language commands (`이번에는`, `this time`) preserve an existing session sticky language; fixed Marathi (`mr`), Mongolian (`mn`), and Kazakh (`kk`) detection (and Python/JS parity); added `foreign_sentence_hits` / `has_foreign_sentence` and locked `_REWRITE_CACHE` for multi-threaded Hermes gateways.
Adapters & settings (`js/common.mjs`, `js/openclaw.mjs`, `js/pi-extension.mjs`, `js/settings.mjs`, `hooks/run.py`): Pi/Oh My Pi, OpenClaw, DeepSeek Harness, and Claude Code `MessageDisplay` no longer bypass standalone foreign-sentence rewrites on early return; OpenClaw's revise pass only advertises explicitly requested languages in the guard; `js/settings.mjs` lets `PURE_LANGUAGE_CONFIG` override inline config, skips nullish inline entries, and trims `rewrite_model`; Pi/Oh My Pi attach `artifact_check: "warn"` advisories via `tool_result` while OpenClaw falls back to logging in `pure-language.log`; Claude Code `MessageDisplay` merges breaker state onto the latest `display-*.json` instead of clobbering concurrent batches' `fence`/`acc`/`message`, `_save` prunes old `unfixed-` and `pending-` files, and `_turn_lines` matches user prompt entries only (fixing short prompts such as `ok`).
Docs & manifest (`openclaw.plugin.json`, `README.md`, `README.ko.md`): documented OpenClaw's `artifact_check: "warn"` log-only behavior and updated the outdated Claude Code note in `README.ko.md`.

## 0.3.11

Core engines (`engine/core.py`, `js/engine.mjs`): added opt-in, pure `check_artifact` / `checkArtifact`, `extract_artifact_edits` / `extractArtifactEdits`, and `artifact_feedback` / `artifactFeedback` to detect accidental intra-unit mixed-script leaks in edited documents (with Markdown table cell splitting and frontmatter/code/quote/gloss/arrow masking), line-leading/block code comments, and single-line string literals, ignoring Latin words and unchanged `old_text` lines/tokens.
Settings & hosts: added `"artifact_check": "off" | "log" | "warn"` (default `"off"`). Files are never auto-modified. `"log"` records hit snippets to `pure-language.log` without notifying the model; `"warn"` also attaches a short non-forcing advisory in Claude Code, Codex (including `apply_patch`), Hermes, OpenCode v2, and DeepSeek Harness (Pi, Oh My Pi, and OpenClaw support `"log"` audit recording).

## 0.3.10

All hosts: Orca's notice ("You have 1 orchestration message. Run `orca orchestration check …`."), which Orca types into the terminal as a prompt, no longer decides the answer language. Alone in a message it is the host's, like Claude Code's `<task-notification>`; after the user's text it is dropped. It set English five times in one Korean session, and Stop then asked for the Korean answer again in English.
All hosts with a model rewrite: a sentence wholly in another language inside an answer in the target is sent to the model too (unless it is quoted word for word from this turn's tool output or the user's message). Its words are not leaks one by one, so it was never sent: an English answer quoting Korean UI text was no longer taken for an English answer, and after the first sentence of a line the rest stayed English. A rewrite that leaves a sentence in another language is not accepted, and the sentence is sent once more marked whole.

## 0.3.9

Claude Code: the rule is also said once when a session starts, resumes, is cleared or compacted (`SessionStart`, `hooks/run.py session`), naming the moments replies drifted into another language: right after reading tool output, logs, documents or code in another language, after writing code, comments or commit messages in another language, after a subagent reports in another language, and when earlier messages in the conversation were in another language. The per-turn rule only corrected a drifted note afterwards. The note is in the language this session last used, else a `default_language` the user set; with neither it names no language and points at the per-turn rule. Codex keeps its hooks as they were.
Docs: Claude Code users are advised to turn on Claude Code's own `language` setting (`"language": "korean"` in `~/.claude/settings.json`), which Claude Code passes to the model as an instruction to always answer in that language.
Claude Code: when the display step leaves lines of a reply in another language untranslated, Stop asks the model to write only those lines again, and only when they are in the final answer. It used to ask for the whole reply again (an extra turn about as long as the reply) whenever any batch of the turn, even a progress note, failed to translate, though the rest had already been shown translated.
Claude Code: Stop waits for every batch still being rewritten. Batches run side by side and shared one "pending" field, so the first to finish cleared it and Stop could decide before the last batch was shown. Each batch now holds its own marker file (`pending-*` in the plugin's data folder; one older than 45 s is taken as a stopped process, and one older than 5 minutes is removed at the next prompt).
Claude Code: a chunk the model answers with the wrong number of lines (`reply not in the expected shape`, back in seconds) is sent again one line per call, side by side, while less than half the deadline has passed (at most 12 lines). It used to be shown as written. With `log` on, the retry is written to the log (`rewrite-retried`).

## 0.3.8

Settings: `default_language` is normalized to one of the 54 codes. A regional code (`ko-KR`, `pt_BR`), a language name (`Korean`, `한국어`, `日本語`) or a common alias (`jp`, `kr`, `iw`, `nb`) is read as its code; anything else falls back to `en`. An unknown value such as `ko-KR` used to become the target as written, so a reply in Korean was taken for a reply in the wrong language.
Pi / Oh My Pi / OpenClaw / OpenCode / DeepSeek Harness: model rewrites pause for 2 minutes after two failures in a row (an error, a timeout or a reply that is not the expected JSON), as in Hermes and Claude Code. One failure used to pause rewrites in every session for 10 minutes.
All hosts: only the words of the user's own sentences stay allowed in later turns. Words of a pasted block, a code block, terminal or log lines, a `>` quote, a URL or a path are allowed in that turn's answer only; a pasted English log used to exempt its words for the rest of the session.
Claude Code (Windows): batches of an answer were shown untranslated. Claude Code runs the display hook of the next batch while one is still rewriting, and on Windows saving the state fails while another process has the file open ("PermissionError [WinError 5]"); the hook stopped before the rewrite, so the batch was shown as written. Saving now retries for up to about 1.5 s, and a state that still cannot be saved no longer stops any hook: the batch is shown fixed, and the turn's rule and corrections are still added.
Claude Code: a long batch (a whole reply in another language) was rewritten in one model call that could outlast the deadline (12 lines took 10–12 s against 15 s, longer while the session itself was busy), and then the whole batch was shown untranslated. The display step now splits it into chunks of four or more lines (six at most) that run side by side, each with its own deadline: the same 12 lines take about 8 s, and a chunk that fails leaves only its own lines as written. With `log` on, a failed call writes why (`rewrite-failed`: timeout, exit code or error) to the log.
Development: GitHub Actions runs the JavaScript tests, the Python tests, `tests/parity.py` and the new `tests/check_manifests.py` (JSON and `plugin.yaml` parse, all manifests carry one version, `default_language` choices match the engine's languages) on Linux and Windows with Python 3.8 and 3.13. `npm run test:py` and `npm run test:all` run the Python side locally.

## 0.3.7

Hermes: `plugin.yaml` did not parse since 0.3.4 (a `: ` inside the unquoted `tool_reminder` description), so Hermes refused to install or update the plugin ("mapping values are not allowed here") and stayed on 0.3.3. The description is quoted, and a test checks that no plain value in `plugin.yaml` holds `: ` or ` #`.

## 0.3.6

Codex on Windows: every hook failed ("hook failed" on each prompt, tool call and stop), so no rule was added and nothing was checked. Codex runs a hook command through PowerShell on Windows (pwsh 7, else Windows PowerShell 5.1), where the POSIX command could not work: `sh` is not on PATH outside Git Bash, `${CLAUDE_PLUGIN_ROOT}` is read as an empty PowerShell variable, `python3` / `python` are the Microsoft Store placeholders, and `||` is a syntax error in 5.1. The Codex hooks now carry `commandWindows`, which runs `hooks/run.cmd`: the same Python search as `run.sh` (`python3`, `python`, `py -3`, then python.org and uv folders), remembered in `python-path-win`; without Python it exits quietly (`{}` for Stop). Trust the hooks again in `/hooks` after updating.

## 0.3.5

Claude Code: leaking lines are now rewritten before they are shown (`MessageDisplay`, `hooks/run.py display`), answers and progress notes alike, instead of a correction turn after the answer. Claude Code cannot change an answer once shown, so the `Stop` correction repeated the sentence under a heading ("표현 정정") and the reply read twice. Clean lines pass at once; a leaking line goes to a small model through the user's own `claude` (`claude -p --model haiku`, no tools, no settings so no hooks, no saved session; `rewrite_model` picks another) and is shown fixed, with the word tables as the fallback (two failures in a row pause model calls for 2 minutes). A batch inside an open code block stays code. The transcript keeps the original, so the next turn gets the full rule. `Stop` asks for no correction once the session shows answers this way (it waits for a running rewrite); Codex and Claude Code without `MessageDisplay` keep the correction turn.
Claude Code: the rewrite instructions add that a tool or command name goes after a short description, in parentheses and backticks (`Rust 정적 검사(`clippy`)`), as the turn rule already asks; the model otherwise kept `clippy` as a name and the line stayed unfixed.
Claude Code / Codex: hooks no longer take Claude Code for Codex when the input carries `turn_id` (`MessageDisplay` does); Claude Code sends `prompt_id` with every event. Codex reads its own `hooks/codex-hooks.json` (the same hooks without `MessageDisplay`).
Claude Code: a message written in another language altogether is translated line by line on display too (the message so far decides, so a short line of it is not mistaken for a quote); only a reply the display step could not translate at all still gets one correction turn.
Pi / Oh My Pi / DeepSeek Harness (`stream_buffer` on): words left unfixed after the in-place rewrite no longer start a correction turn, which repeated sentences the screen already showed fixed; they tighten the next turn's rule, and only a reply still in another language altogether is asked for again.
Codex / OpenCode / DeepSeek Harness (`stream_buffer` off): these hosts cannot change a reply once shown (Codex hooks have no output that replaces a message; OpenCode has no message-edit API and its model-call hook covers only AI SDK providers), so the correction no longer restates sentences: the model adds a one-line heading and a list of `original` → replacement, one per line.

## 0.3.4

Claude Code / Codex: a progress note (the text before a tool call) written in another language now gets a one-line correction next to the tool result (`PostToolUse`, `hooks/run.py tool`). Notes drifted into English after the model read English tool output (`No Python here, so I'll make the edits with the Edit tool instead.` in a Korean turn), and with only `UserPromptSubmit` and `Stop` nothing reached the model until the turn ended. The note is read from the transcript (this turn only), nothing is added while notes stay in the answer language, and parallel tool calls report a note once. `tool_reminder: false` turns it off.
Core engines (`engine/core.py`, `js/engine.mjs`): Claude Code's `<task-notification>` (a background command finished, delivered as a turn of its own and often absorbed mid-turn) is a host notice: its task ids and English summary chose Czech, then English, in the middle of a Korean session, and the plugin itself told the model to switch. The hook also keeps the user's turn for the `Stop` check instead of replacing it with the notice.
Core engines: text Claude Code wraps in `<pasted_content id="…">` is pasted material, like `>` quotes: its languages are allowed but it does not decide the answer language. A Korean request above a pasted Korean design doc whose last line was `npm run typecheck, npm run lint, …` was answered in English.
Claude Code / Codex: `hooks/run.sh` remembers the Python it found (`python-path` in the plugin data folder) and starts it directly next time: the search costs about 0.4 s on Windows (Store placeholders first), one Python about 0.1 s, which matters now that a hook runs after every tool call.

## 0.3.3

Hermes (`__init__.py`): the `pure_language_rewrite` auxiliary slot now registers with `defaults={"reasoning_effort": "none"}` (retried without `defaults` on hosts that do not take it). Hermes sent the rewrite with no reasoning field, so a reasoning main model thought first: local Qwen3.8 at `xhigh` spent 77 s and 3,745 thinking tokens on one line, every rewrite hit the 15 s deadline, and leaks such as `안 Suchように` reached Discord unfixed. With reasoning off the same call returns in 1.7 s. A user-set `auxiliary.pure_language_rewrite.reasoning_effort` still wins.
Hermes: the rewrite breaker no longer pauses every session for 10 minutes after one failure. It trips after two failures or timeouts in a row and pauses for 2 minutes; a success clears the count.
Core engines (`engine/core.py`, `js/engine.mjs`): channel history that a Hermes gateway puts above the user's message (Discord reply context and recent messages, Slack threads; everything before the `[New message]` line) is no longer read as the user's words. In the `안 Suchように` answer the user had typed only `등록 2`, but the bot's English shutdown and cron notices in the reply context added English to the allowed languages, so `Such` was not even detected and the rewrite was told "Keep English text as is". The history stays quotable (Hermes passes it as attached context) and `channel_context()` / `channelContext()` return it.
Core engines: a line the model returns unchanged (or still leaking) is sent once more with its leaked words wrapped in `⟦ ⟧`, and the instructions then say to replace each marked word, never just delete it. With reasoning off, local Qwen returned `스크립트에 경로를 박아서 다시는 안 Suchように 고쳐놨으니…` unchanged every time when sent alone; marked, it came back as `…다시는 그렇게 하지 않도록 고쳐놨으니…`. The second try runs only when the first answer came within `retry_within` (default 3 s), so both calls fit the host's hook limit, and each marked line is asked once (cached). Words the local rules can fix are not sent again. `rewrite_instructions()` / `rewriteInstructions()` take the sent `lines` to add the mark rule only when needed.
Hermes: leaks that stay unfixed are logged even when the answer goes out unchanged (before, nothing was written, so such answers left no trace). Adapters (`js/common.mjs`): a failed second try no longer discards what the first call fixed.
Claude Code / Codex: the hooks start `hooks/run.sh`, which runs the first working Python 3.8+ among `python3`, `python`, `py -3` and the usual Windows install folders. On Windows `python3` and `python` are often Microsoft Store placeholders, so every hook failed with "Python was not found" even with Python installed. With no Python, Claude Code shows one notice. `.gitattributes` keeps `*.sh` at LF so a CRLF checkout cannot break the script; without `sh` the hooks fall back to `python3`, then `python`.

## 0.3.2

Hermes (`__init__.py`): `_rewriter()` now propagates caller `contextvars` via `contextvars.copy_context().run(...)` into the bounded timeout worker thread, fixing `UnscopedSecretError` failures on Hermes multiplexed gateways (`gateway.multiplex_profiles: true`) where `ctx.llm.complete_structured()` requires the active profile's secret scope and `HERMES_HOME`.
Core engines (`engine/core.py` and `engine/data/tables.json` for `js/engine.mjs`): added common Chinese email/inbox terms (`收件箱`, `收件函`, `收件盒`, `收件`, `发件箱`/`發件箱`, `发件`/`發件`, `邮箱`/`郵箱`, `邮件`/`郵件`) to `_WORDS` so local fallback never turns `收件` into Hanja reading `수건`.

## 0.3.1

Core engines (`engine/core.py` and `js/engine.mjs`, Korean turns): 4+ letter all-caps fragments glued straight onto Korean predicate endings (`ECONOM합니다`, `VERIFY했다`, `OPTIMIZE하는`, `ECONOM적인`, etc.) are no longer skipped as acronyms and now reach the rewriter (or get flagged/marked when unrewritten). Unregistered 4+ letter acronyms followed by Korean particles or compound nouns (`CORS를`, `REST로`, `UUID가`, `GDPR을`, `MBTI가`, `CASE문`, `UPDATE문`), short caps (`CPU를`, `MVP를`, `PM과`, `PR합니다`), and spaced quotes stay exempt.
Manifests & docs: added `default_language` dropdown choices (`plugin.yaml`, `openclaw.plugin.json`) and documented all 54 ISO 639-1 language codes.

## 0.3.0

New hosts: OpenCode (v2 server plugin via `js/opencode.mjs` and `exports["./server"]`) and DeepSeek Harness (`dsh` Cordis bundle via `js/dsh.mjs` + `cordis.patch.yml`). OpenCode v2 injects the guard via `session.hook("context")`, collects tool output and attaches reminders via `tool.hook("execute.after")`, and steers corrections on `experimental.idle` via `ctx.session.synthetic`. DeepSeek Harness registers `systemPrompt.section`, attaches reminders in `tools/post-execute`, cleans and rewrites `text` blocks in-stream via `llm/stream` (`ctx.llm.prepareCall`, with `stream_buffer: false` to stream raw deltas instead), and falls back to `agent/turn-stopping` (`agent.steer`). Both reuse `tool_reminder: true`.
Hermes: added `config_schema`, `license`, and `homepage` to `plugin.yaml`; read runtime config via `ctx.get_config()` with thread locking, dynamically gate `tool_reminder` hooks, scope `_NOTE_CACHE` by allowed languages, keep `--- Attached Context ---` file paths verbatim-exempt, and clean up `inline_shell_exec` scanner false positives so `hermes plugins validate` passes with zero warnings.
Core engines & adapters: handled CRLF line endings and CommonMark nested fences, same-script and `zh`→`ja` whole-answer detection, preserved CJK punctuation when allowed, Markdown link label and relative destination handling, double-backtick and CJK sentence splitting, gloss hit tracking, contractions and expanded Latin ranges, Oh My Pi streaming renderer safety (unclosed backticks, subagent isolation, reasoning model token budget and invalid-JSON fallback), Claude Code `Stop` `decision: "block"`, and OpenClaw session isolation and `stop_action: "off"`.

## 0.2.6

File paths, URLs and Hermes `MEDIA:` lines are no longer changed. A Windows path such as `C:\Users\x\【KOREC専用】履歴書.xlsx` outside backticks had its Japanese characters and brackets rewritten (`[KOREC전용]이력서`), so the file link pointed at a file that does not exist. Paths (Windows drive, UNC, POSIX, `~/`, `./`), URLs and the rest of a `MEDIA:` line are masked before cleaning, keeping their length so the "Hangul within 40 characters" test reads the line as before, and a model rewrite that alters a path is rejected. Both engines; on 1,240 past answers nothing else changed.
Hermes: with `"hold_stream": true`, progress notes are cleaned before they are shown when Hermes has the `transform_interim_message` hook (a held turn used to drop them). A note in another language is rewritten by the model; one that stays foreign is not shown. On older Hermes the hook is not registered and held turns keep dropping notes.

## 0.2.5

Attached files no longer decide the answer language. Hermes appends an English `--- Attached Context ---` block (and `--- Context Warnings ---`) below the typed text for every `@file:` reference; the language was read from the last lines, so a Korean request with an attachment got an English rule. Everything from that marker to the end is now dropped before the language is decided, in both engines.

## 0.2.4

Host-notice patterns run on every user message and are now linear: the wrapper-tag pattern no longer lets its word and separator parts overlap (a 200-character `[A-A-A…` line took exponential time before) and its tail is capped at 200 characters; a multi-line notice is matched line by line for at most 40 lines instead of `.*?` over the rest of the message. Timing tests cover both engines.
Hermes: settings are read from the active profile's home when a hook runs (`hermes_constants.get_hermes_home()`), so one gateway serving several profiles uses each profile's `pure-language.json`.

## 0.2.3

Unfixed leaks are left as written by default; `"mark": true` restores the ⚠ marks, now placed after the original text instead of replacing it.
Words the user typed anywhere in the session (product and process names such as `gufo`) stay allowed in later turns, not only in the turn that used them.
Hermes: earlier progress notes written in another language are shown to the model in the answer language (`llm_request` middleware; one bounded rewrite call per request for up to 8 notes, cached), so the model stops copying them. The stored transcript is unchanged.
The correction for earlier turns' notes no longer claims the note just written was in the wrong language.

## 0.2.2

Hermes watches each progress note (`on_interim_message`); when one comes out in another language, the next tool result carries an explicit correction instead of the plain rule. When earlier progress notes in the conversation are in the wrong language (the model copies its own habit), the turn starts with the full rule and the first tool result carries the correction.
A message of a few Latin-script words (`continue`, `ok`, `go on`) keeps the conversation's language, or the configured default right after a restart, instead of switching to English.

## 0.2.1

Progress notes between tool calls stay in the answer language: Hermes appends the one-line rule to each tool result (`transform_tool_result`; English output in an English turn is left alone; `tool_reminder: false` turns it off).
Language detection: Korean language commands count only as requests (`영어로 대답해`, `영어로 답해 줘`), not descriptions (`자꾸 영어로 대답하고`); the host's wrapper tags (`[OUT-OF-BAND USER MESSAGE …]`) are ignored, and a message that is only a host notice (`[IMPORTANT: Background process …]`) keeps the previous language.

## 0.2.0

New hosts: OpenClaw, Pi and Oh My Pi, through a dependency-free JavaScript port of the engine (`js/engine.mjs`) that reads the same word tables as the Python engine; `tests/parity.py` keeps the two identical.
Pi / Oh My Pi replace the finished message (`message_end` / `assistant_message`), ask for another pass when that fails, and Oh My Pi hides leaked words while the answer streams. OpenClaw rejects a leaking draft and has the model write it again (`before_agent_finalize`), and cleans outgoing replies.
Every leaking line is now rewritten by a model by default; word tables and Hanja readings are only the fallback (`local_fix: "first"` restores the old order). `stop_min_hits` defaults to 1.
Language detection ignores notices the host appends to the user message (`[System: ...]`) and the plugin's own rule line, and no longer treats a question about an earlier reply (`왜 영어로 대답했지?`) as a language command.
Words right before a sentence-ending period (`legally.`) are caught; file names like `file.txt` are still skipped.

## 0.1.0

First public release: Hermes Agent plugin, Claude Code and Codex hooks, 54 languages.
Pasted terminal/log material is not treated as a language, and the answer may quote this turn's command and tool output word for word.
A message that is only pasted command output keeps the conversation's language; answers written wholly in the wrong language are rewritten (Hermes) or restated (Claude Code, Codex).
Cost: one-line rule per turn (full rule only after a leak), sentence-level rewrites, shorter rewrite prompt, `stop_min_hits` for Claude Code / Codex.
Reliability: hard deadline on the rewrite call and a 10-minute pause after a failure, so Hermes' 30 s hook limit never drops the whole fix; foreign runs woven into Korean sentences are caught even when that language is allowed.
Guard: ask for translated terms with the original once in parentheses (the old "originals in backticks" wording made models keep untranslated terms); pasted-material languages are no longer announced as allowed.
