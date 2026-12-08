# pure-language

Keep every answer in **one language**. `pure-language` works out which language
an answer should be in, tells the model up front, and checks the finished answer
for words and characters that leaked in from other languages — the stray
English word in a Korean answer, Chinese characters in a Japanese one, Korean
inside an English reply.

Works with **Hermes Agent**, **Claude Code**, **Codex**, **OpenClaw**, **Pi**, **Oh My Pi**,
**OpenCode** and **DeepSeek Harness**. The Python engine uses only the standard
library; the JavaScript engine (for OpenClaw, Pi, Oh My Pi, OpenCode and DeepSeek Harness)
has no dependencies. Both read the same word tables and are checked against each other
(`tests/parity.py`).

## How the target language is chosen

1. An explicit command in your message wins and stays in force for the session:
   `answer in English`, `영어로 답해줘`, `日本語で答えて`, `用中文回答`. A one-off
   form (`this time`, `이번에는`) applies to that turn only. `다시 한국어로` or
   `answer in Korean` switches back.
2. Otherwise, the language you wrote in. Pasted quotes (`>` lines) and code are
   ignored, and the last line you wrote decides, so pasting a Japanese email and
   asking about it in Korean gives a Korean answer.
3. Very short messages (`ok`, `thanks`) keep the previous turn's language;
   with no history the `default_language` setting applies (`en` by default).

Requests for partial foreign text (`일본어로 메일 초안 써줘`, `translate this into
French`) keep the answer language and **allow** the second language. Languages
of pasted material are allowed too, so quoting them is never "corrected".

54 languages across 22 scripts are detected: Korean, Japanese, Chinese,
English, Spanish, French, German, Portuguese, Italian, Dutch, Swedish, Danish,
Norwegian, Finnish, Polish, Czech, Romanian, Hungarian, Turkish, Indonesian,
Malay, Filipino, Vietnamese, Swahili, Russian, Ukrainian, Bulgarian, Serbian,
Kazakh, Mongolian, Greek, Arabic, Persian, Urdu, Hebrew, Hindi, Marathi,
Nepali, Bengali, Punjabi, Gujarati, Tamil, Telugu, Kannada, Malayalam,
Sinhala, Thai, Lao, Burmese, Khmer, Georgian, Armenian, Amharic, Tibetan.

Only requests count as commands: `영어로 대답해` switches, while `왜 영어로
대답했지?`, `자꾸 영어로 대답하고` or `why did you answer in English?` talk about
earlier replies and do not. Notices and wrapper tags the host adds to your
message (`[System: ...]`, `[OUT-OF-BAND USER MESSAGE …]`, the `--- Attached Context ---` block
below an `@file:` reference) and the plugin's own
rule line are ignored; a message that is only a host notice (a background job
finished, including Claude Code's `<task-notification>`) keeps the previous language, and so does a message of a few English
words (`continue`, `ok`).

## What counts as a leak

* Any script that does not belong to the target language (Hangul in a Japanese
  answer, Cyrillic in a Korean one, Han characters in an English one…).
* Han characters outside Japanese use (JIS X 0208/0212/0213 + Jōyō) in a
  Japanese answer, i.e. Simplified-Chinese-only characters.
* Common English words or runs of English words inside a non-English answer,
  and distinctive English words inside other Latin-script languages (cognates
  such as French `important` or German `also` are left alone).

Never touched: code blocks and inline code, URLs, file paths (Windows, UNC,
POSIX, `~/`, `./`) and Hermes `MEDIA:` lines, ACRONYMS, proper
nouns, common tool names (`git`, `npm`, `docker`…), and anything you typed
yourself in that message.

Technical material is not language either:

* Pasted terminal sessions, logs and stack traces (shell prompts such as
  `PS C:\>`, `$`, `kd>`, `>>>`, ANSI colour codes, timestamps, `Traceback`…)
  are ignored when choosing the target language, and such lines in an answer
  are left as they are.
* A shell prompt line (`PS C:\> wpr -status`) starts an output block: the lines
  after it count as command output (banners, status text) until a line in
  another script or a question. A message that is only pasted output keeps the
  conversation's language instead of switching to English.
* Command and tool output of the current turn may be quoted word for word:
  a sentence like `결과에 "Access is denied." 라고 나옵니다` is kept. Only
  stretches of three or more words (or ten or more CJK characters, or
  technical strings) count as a quote, so a single word lifted from the output,
  such as a Japanese term from a fetched web page, is still treated as a leak.
  Hermes, Pi, Oh My Pi, OpenClaw, OpenCode and DeepSeek Harness collect that output through their tool hooks; Claude Code and Codex
  read it from the session transcript.

## How the guard is worded

The guard asks for translated terms, with the original added once in
parentheses only when it helps: `내정 취소(`内定取消し`)`. An earlier wording
("put foreign text in backticks") led models to keep source terms instead of
translating them, giving answers full of backticked Japanese the reader could
not read. Languages found in pasted material are tolerated as quotes but are
never announced as "allowed" in the guard, because models read that as
permission to write in them; only languages the user explicitly asks for are
announced.

## Whole answers in the wrong language

If the prose of an answer (code, paths and terminal output aside) is almost
entirely in another language, for example an English reply in a Korean
conversation, the whole answer is treated as one leak. Hermes, Pi, Oh My Pi and DeepSeek Harness
rewrite every prose line in one call (code blocks, inline code, links and list structure are
kept); if that call fails, the answer is left untouched rather than covered in
`⚠` marks. OpenClaw rejects the draft and has the model write it again; OpenCode, Claude
Code and Codex ask the model to repeat the reply in the right language.

## What each host can do

| | Guard before the answer | How a leaking answer is fixed |
|---|---|---|
| Hermes Agent | `pre_llm_call` | the answer is **replaced** by a rewritten copy (`transform_llm_output`) |
| Oh My Pi | hidden message (`before_agent_start`) | the finished message is **replaced** (`assistant_message`); while it streams, a display renderer hides leaked words; only a reply left in another language altogether is asked for again (`session_stop`) |
| Pi | hidden message (`before_agent_start`) | the finished message is **replaced** (`message_end`); the screen redraws with the fix; only a reply left in another language altogether is asked for again (`agent_before_settle`) |
| OpenClaw | `before_prompt_build` | the draft is rejected and the model writes the whole reply again (`before_agent_finalize` → revise); outgoing replies are cleaned too (`reply_payload_sending`, `message_sending`) |
| DeepSeek Harness | `systemPrompt.section` | `text` blocks are cleaned or **rewritten in-stream** before display and storage (`llm/stream`, when `stream_buffer` is on); a reply left in another language altogether steers one correction (`agent/turn-stopping`) |
| OpenCode (v2) | `session.hook("context")` | the finished reply is checked on `experimental.idle` and the model adds a short list of replacements, `original` → translation, without repeating its sentences (`session.synthetic`) |
| Claude Code | `UserPromptSubmit` | leaking lines are **rewritten before they are shown** (`MessageDisplay`), answers and progress notes alike; the transcript keeps the original, and a progress note in another language also gets a correction next to the tool result (`PostToolUse`); when a session starts or resumes, the moments a reply tends to drift (right after reading tool output in another language, after writing code or commit messages in another language) are named up front (`SessionStart`) |
| Codex | `UserPromptSubmit` | the model adds a short list of replacements, `original` → translation, without repeating its sentences (`Stop`); a progress note in another language gets a correction next to the tool result (`PostToolUse`) |

By default every leaking line is **rewritten by a model**. Word tables and Hanja
readings can read awkwardly (Japanese `書類選考` read as Korean sounds gives a
wrong term), so they are only the fallback when the model call fails or times
out. `"local_fix": "first"` restores the cheaper order (rules first, the model
only for what they cannot fix). Markdown structure (list markers, table pipes,
inline code, links) must survive a rewrite or it is discarded. The answer is
never lost.

### Host limits

* **Pi:** text that has already streamed stays on screen until the reply is
  finished; Pi has no hook for drawing answer text. The final screen shows the
  fixed reply.
* **Oh My Pi:** the streaming display needs the `extensionRenderers.assistantText`
  setting (`omp config set extensionRenderers.assistantText true`).
* **Hermes progress notes** (text between tool calls) appear while they are
  written, so a note in the wrong language is corrected only afterwards: the
  next tool result tells the model, and later requests show it the rewritten
  note. With `"hold_stream": true` on a Hermes that has the
  `transform_interim_message` hook, each note is cleaned before it is shown and
  one that stays in another language is not shown; replies then arrive whole
  instead of streaming.
* **OpenClaw with a Claude CLI login** (`claude-cli` runtime): OpenClaw runs the
  turn inside Claude Code and fires no finalize or transcript hook, so only the
  guard and outgoing replies are handled; the stored history keeps the raw
  reply. The embedded runtime (API-key providers) gets the full pipeline.
* **OpenCode (v2):** OpenCode v2 removed the old `experimental.text.complete` hook, so answers cannot be rewritten in place after streaming. Like Claude Code / Codex, leaked replies are caught on `experimental.idle` and trigger a follow-up turn listing the replacements (OpenCode has no API to edit a message, and its model-call hook covers only AI SDK providers).
* **DeepSeek Harness (`dsh`):** with `stream_buffer: true` (default), `reasoning` and `tool-call` deltas stream live, while each `text` block is buffered until it completes so leaked words never flash on screen and only cleaned text is saved. Set `"stream_buffer": false` to stream raw text deltas immediately and fall back to an `agent/turn-stopping` replacement list instead.
* **OpenClaw on Windows:** reloading a plugin in a running Gateway can fail with
  `EPERM` while OpenClaw links its own package; restart the Gateway instead.

## Install

### Hermes Agent

```bash
hermes plugins install joowon-jang/pure-language
hermes plugins enable pure-language
```

### Claude Code

```bash
claude plugin marketplace add joowon-jang/pure-language
claude plugin install pure-language@pure-language
```

Also turn on Claude Code's own response language setting. With it in `~/.claude/settings.json`, Claude Code passes "always respond in this language" to the model directly; the plugin's rule is a line added to each turn, and the two together keep progress notes from drifting into another language. The value is a language name, not a code.

```json
{ "language": "korean" }
```

### Codex

```bash
codex plugin marketplace add joowon-jang/pure-language
codex plugin add pure-language@pure-language
```

Codex does not run plugin hooks until you trust them: open `/hooks` in the CLI
(or **Settings › Hooks** in the desktop app) and trust the three `pure-language`
hooks. The Claude Code and Codex hooks start `hooks/run.sh`, which runs the first
working Python 3.8+ among `python3`, `python` and `py -3`, then the usual Windows
install folders (python.org, uv). The Microsoft Store placeholders for `python3` and
`python` are skipped, so they no longer fail every hook with "Python was not found".
The Python found is remembered in the plugin data folder (`python-path`), so later
hooks skip the search; delete that file after moving Python.
On Windows, Codex runs hook commands through PowerShell, where `sh` is usually missing, so
its hooks use `hooks/run.cmd` instead (`commandWindows`); it searches the same way and
remembers the result in `python-path-win`. After updating from 0.3.5 or earlier, trust the
hooks again in `/hooks`.
In Claude Code the rewrite runs through your own `claude` (`claude -p` with a small
model, `haiku` unless `rewrite_model` says otherwise, no tools, no settings and no saved
session), so it uses your login and plan. Clean lines are shown at once; a leaking line
waits for the rewrite (a few seconds). If the rewrite fails, the word tables fix what they
can and the line is shown. Since the answer is already fixed on screen, Claude Code asks
for no correction turn; Claude Code versions without `MessageDisplay` and Codex still do.
With no Python at all, Claude Code shows one notice and the checks stay off. Where
there is no `sh`, the hooks fall back to `python3`, then `python`.

### Oh My Pi

```bash
omp plugin install github:joowon-jang/pure-language
omp config set extensionRenderers.assistantText true   # hide leaks while streaming
```

### Pi

```bash
pi install git:github.com/joowon-jang/pure-language
```

### OpenClaw

```bash
openclaw plugins install git:github.com/joowon-jang/pure-language --force --accept-capabilities
openclaw config set plugins.entries.pure-language.hooks.allowConversationAccess true
```

`--force` confirms a source outside ClawHub; the plugin is enabled on install.
It declares conversation read access, and OpenClaw needs the last setting to
run conversation hooks for plugins it does not bundle. Restart the Gateway.

### OpenCode (v2)

```bash
opencode plugin add github:joowon-jang/pure-language
```

### DeepSeek Harness (`dsh`)

```bash
dsh plugin --profile <profile> add github:joowon-jang/pure-language
```

Replace `<profile>` with a CLI profile such as `tui`, `dsh-tui`, or `web`. (The `desktop` profile is managed by the DeepSeek Harness Desktop app—use the Desktop app or its bundled `dsh` binary.)

## Update

| Host | Command | Notes |
|---|---|---|
| **Hermes Agent** | `hermes plugins install joowon-jang/pure-language --ref <40-char commit SHA> --force` | `hermes plugins update pure-language` only follows the catalog pin, which can lag several releases; installing a commit from the repository updates at once and keeps the plugin enabled. Check with `hermes plugins list` (source `git pinned@<sha>`) |
| **Claude Code** | `claude plugin marketplace update pure-language` then `claude plugin update pure-language@pure-language` | Restart the Claude Code session to apply |
| **Codex** | `codex plugin marketplace upgrade pure-language` then `codex plugin add pure-language@pure-language` | The upgrade only refreshes the marketplace copy; `plugin add` installs the new version. Restart Codex and trust the hooks again in `/hooks` when they changed |
| **Oh My Pi** | `omp plugin install github:joowon-jang/pure-language --force` | Restart any active `omp` session to load the new build |
| **Pi** | `pi update git:github.com/joowon-jang/pure-language` | `pi update` updates all installed extensions |
| **OpenClaw** | `openclaw plugins update pure-language` | Or reinstall with `openclaw plugins install git:github.com/joowon-jang/pure-language --force --accept-capabilities`; restart the Gateway on Windows. `plugins list` shows `provenance-invalid` for any Git install; the status is still `loaded` |
| **OpenCode (v2)** | `opencode plugin remove github:joowon-jang/pure-language`, delete `~/.cache/opencode/npm/git-pure-language-*`, then `opencode plugin add github:joowon-jang/pure-language` | `opencode plugin update` covers npm packages only: the cached lockfile keeps the first commit installed, so `update` and a second `add` both report nothing to do. `opencode plugin list` shows the installed commit |
| **DeepSeek Harness (`dsh`)** | `dsh plugin --profile <profile> add github:joowon-jang/pure-language` | Or `dsh plugin --profile <profile> update pure-language`; use the Desktop bundled `dsh` for `desktop` |

## Settings

Optional JSON file; every key is optional.

| Host | File |
|---|---|
| Hermes Agent | `$HERMES_HOME/pure-language.json` (default `~/.hermes`) |
| Claude Code | `~/.claude/pure-language.json` |
| Codex | `$CODEX_HOME/pure-language.json` (default `~/.codex`) |
| Oh My Pi | `~/.omp/agent/pure-language.json` |
| Pi | `~/.pi/agent/pure-language.json` (or `$PI_CODING_AGENT_DIR`) |
| OpenClaw | `plugins.entries.pure-language.config` in `openclaw.json`, or `~/.openclaw/pure-language.json` |
| OpenCode | `~/.config/opencode/pure-language.json` (or `$OPENCODE_CONFIG_DIR/pure-language.json`), plugin options, or `~/.pure-language/settings.json` |
| DeepSeek Harness | `$DSH_HOME/pure-language.json` (default `~/.dsh`), `cordis.patch.yml` plugin config, or `~/.pure-language/settings.json` |

`PURE_LANGUAGE_CONFIG=/path/file.json` overrides all of them.

```json
{
  "default_language": "ko",
  "rewrite": true,
  "hold_stream": false,
  "timeout": 15,
  "max_lines": 20,
  "stop_action": "rewrite",
  "log": false
}
```

| Key | Default | Meaning |
|---|---|---|
| `default_language` | `en` | Language code used when a message is too short to detect and there is no earlier turn (dropdown in Hermes and OpenClaw; JSON setting elsewhere). `ko-KR`, `Korean` and `한국어` are read as `ko`; an unknown value falls back to `en`. Codes: `am` (Amharic), `ar` (Arabic), `bg` (Bulgarian), `bn` (Bengali), `bo` (Tibetan), `cs` (Czech), `da` (Danish), `de` (German), `el` (Greek), `en` (English), `es` (Spanish), `fa` (Persian), `fi` (Finnish), `fr` (French), `gu` (Gujarati), `he` (Hebrew), `hi` (Hindi), `hu` (Hungarian), `hy` (Armenian), `id` (Indonesian), `it` (Italian), `ja` (Japanese), `ka` (Georgian), `kk` (Kazakh), `km` (Khmer), `kn` (Kannada), `ko` (Korean), `lo` (Lao), `ml` (Malayalam), `mn` (Mongolian), `mr` (Marathi), `ms` (Malay), `my` (Burmese), `ne` (Nepali), `nl` (Dutch), `no` (Norwegian), `pa` (Punjabi), `pl` (Polish), `pt` (Portuguese), `ro` (Romanian), `ru` (Russian), `si` (Sinhala), `sr` (Serbian), `sv` (Swedish), `sw` (Swahili), `ta` (Tamil), `te` (Telugu), `th` (Thai), `tl` (Filipino), `tr` (Turkish), `uk` (Ukrainian), `ur` (Urdu), `vi` (Vietnamese), `zh` (Chinese) |
| `rewrite` | `true` | Hermes / Claude Code: rewrite unfixable lines with the model (off = local rules and `⚠` only) |
| `hold_stream` | `false` | Hermes: do not stream; show only the cleaned answer. If the cleaner fails, Hermes shows a fixed notice instead of the answer. On a Hermes with `transform_interim_message`, progress notes are cleaned before they are shown (a note that stays in another language is hidden); without it they are hidden |
| `timeout` | `15` | Hard deadline in seconds for the rewrite call (5–20). Hermes cancels a hook after 30 s and then skips it for 60 s, so the plugin stops waiting first and keeps the local fixes. After two failures or timeouts in a row, model rewrites pause for 2 minutes; one success clears the count |
| `max_lines` | `20` | Hermes / Claude Code: most lines sent in one rewrite call |
| `stop_action` | `rewrite` | Codex (and Claude Code without `MessageDisplay`): `rewrite` asks for a short correction, `off` only injects the guard |
| `stop_min_hits` | `1` | Claude Code / Codex / OpenClaw / Pi / OpenCode / DeepSeek Harness: distinct leaked words needed before asking the model for a correction (an extra turn). Raise it to save cost; fewer only tighten the rule for the next turn. A reply in the wrong language always triggers it |
| `mark` | `false` | Put ⚠ after a leak that neither the model nor the rules could fix (default: leave it as written) |
| `tool_reminder` | `true` | Claude Code / Codex: after a tool call whose progress note was in another language, add a one-line correction next to the tool result (nothing while notes stay in the answer language). Hermes / OpenCode / DeepSeek Harness: add the one-line rule after each tool result, so progress notes written after reading (usually English) tool output stay in the answer language. English output in an English turn is left alone. On Hermes, when a progress note comes out in another language (or earlier notes in the conversation did), the next tool result says so explicitly, and later requests show the model that note in the answer language (`llm_request` middleware) so it does not copy it |
| `stream_buffer` | `true` | DeepSeek Harness: buffer each `text` block inside `llm/stream` so leaking lines are cleaned/rewritten before display and storage (`false` streams raw text deltas immediately and relies on an `agent/turn-stopping` replacement list) |
| `local_fix` | `fallback` | `fallback`: the model rewrites every leaking line, word tables and Hanja readings only when it cannot. `first`: rules first, the model only for what they cannot fix (cheaper, can read awkwardly) |
| `rewrite_model` | (empty) | Claude Code: model for `claude -p --model` (alias or full name; empty = `haiku`). Oh My Pi / Pi / DeepSeek Harness: model for rewrites as `provider/id` (default: Oh My Pi's `@smol` role, then the session/active model). OpenClaw: model ref for `api.runtime.llm.complete`; choosing one needs `plugins.entries.pure-language.llm.allowModelOverride: true` |
| `artifact_check` | `off` | Inspect edited files (documents, line-leading comments, single-line strings) for mixed scripts without changing files: `off` (disabled), `log` (record snippets to `pure-language.log` only), or `warn` (also attach a short non-forcing advisory; OpenClaw logs to `pure-language.log` only) |
| `log` | `false` | Write leak snippets (about 20 characters around each hit, never whole answers) to a local log |

On Hermes the rewrite call uses the plugin's own auxiliary slot,
`pure_language_rewrite`. It follows your main model until you pin another one
on the Models page (**Show auxiliary** → `Language rewrite` → **Change**), with
`hermes config set auxiliary.pure_language_rewrite.model <model>`, or in `config.yaml`:

```yaml
auxiliary:
  pure_language_rewrite:
    provider: anthropic
    model: claude-haiku-4-5
```

The slot turns reasoning off by default (`reasoning_effort: none`; on a route that cannot
disable it, Hermes steps up to its lowest level). A rewrite is a short, format-preserving
edit, and a reasoning model left at its default effort thinks first: a local Qwen at `xhigh`
took 77 s for one line and missed the deadline every time. To turn reasoning back on, set
`hermes config set auxiliary.pure_language_rewrite.reasoning_effort low`.

A small model sometimes returns a short line unchanged. When the first answer came back
within 3 seconds, the plugin sends such a line once more with its leaked words marked
(`⟦Such⟧⟦ように⟧`), and the model translates them. A line that still leaks is logged
(with `log` on) even when the answer goes out unchanged.

On Discord and Slack, Hermes puts the channel history (the replied-to message, recent
messages, the bot's own notices) above your message. Only the text after `[New message]`
counts as yours: the history does not decide or widen the answer language, though the
answer may still quote it.

## Cost

The plugin is built to add as few tokens as possible:

* **Per turn:** a one-line rule (about 40–100 characters) is added. The full rule
  (about 300 characters) is used only on the turn after a leak was found.
* **Clean answers:** no model call at all.
* **Leaky answers:** only the lines (long lines: only the sentences) that leak
  are sent, with a short instruction and an output budget sized to the input.
  Results are cached. Claude Code sends them to a small model through your `claude`.
  OpenClaw, OpenCode and Codex use the session model for one extra pass instead.
* **Rewrite model:** any small model is enough; `claude-haiku-4-5` handled both
  single-word fixes and whole-answer rewrites in testing.
* To trade quality for cost, set `"local_fix": "first"` and raise `stop_min_hits`.

## Disclosures

* **Model calls.** Hermes: when an answer has leaks the local rules cannot fix,
  one extra call to your configured model rewrites those lines (usually 1–5
  seconds and a few hundred tokens). Oh My Pi / Pi / DeepSeek Harness: the same rewrite through the
  host's model library and credentials (`ctx.llm.prepareCall` on DeepSeek Harness). OpenClaw: `api.runtime.llm` (falling
  back to an isolated run through the agent's runtime), and one more model pass
  for a leaking draft. Claude Code: the leaking lines go to `claude -p` with a small model
  (`haiku` by default; about 3–5 seconds and well under a cent per call, on your plan).
  OpenCode / Codex: a leaky answer triggers one short follow-up turn. Clean answers cost
  nothing extra.
* **Request rewriting (Hermes).** Progress notes of earlier steps that are in
  another language are replaced, in the request only, by a rewritten copy (one
  bounded model call for up to 8 notes, cached). The stored transcript is not
  changed.
* **Prompt additions.** A one-line rule is added to your message each turn, and
  in Hermes, OpenCode and DeepSeek Harness also attached to tool results (about 40–100 characters;
  `tool_reminder: false` turns the latter off). Claude Code / Codex add a one-line correction
  after a tool call only when the progress note before it was in another language.
* **Network.** None of its own. The only network use is the model call above,
  made by the host (in Claude Code, by your own `claude` CLI) with its own credentials. The plugin never reads
  credential files.
* **Local files.** Claude Code / Codex keep a small per-session state file
  (target language, allowed languages, the words of your last message) in the
  plugin data directory, or `~/.pure-language/` when the host gives none; files
  idle for 7 days are deleted, as are the empty markers that keep a progress-note correction
  from being sent twice; `python-path` (`python-path-win` for Codex on Windows) holds the Python the hooks run, and a `display-` file
  per session tracks the code block an answer is in and whether a rewrite is running. Hermes, OpenClaw, Pi, Oh My Pi, OpenCode and DeepSeek Harness keep this in memory only. The optional
  log is described above.
* No telemetry and no background processes. The only command run is Claude Code's own
  `claude -p` for a rewrite, with no tools, no settings (so no hooks) and no saved session.

## Development

```bash
python -m unittest discover -s tests      # Python engine and hooks, no model calls
node --test tests/js/                     # JavaScript adapters against fake hosts
python tests/parity.py                    # both engines give the same results
python tests/check_manifests.py           # manifests parse, versions and language choices agree
python tools/export_tables.py             # after editing tables in engine/core.py
hermes plugins validate .
```

`engine/` is the reference engine; `__init__.py` is the Hermes adapter,
`hooks/run.py` the Claude Code / Codex adapter, `js/engine.mjs` the JavaScript
port, `js/pi-extension.mjs` the Pi / Oh My Pi extension, `js/openclaw.mjs`
the OpenClaw plugin, `js/opencode.mjs` the OpenCode v2 plugin and `js/dsh.mjs`
(with `cordis.patch.yml`) the DeepSeek Harness plugin. `PURE_LANGUAGE_DEBUG=1` makes the JavaScript adapters log
one line per hook call (no answer text).

## License

MIT, see [LICENSE](LICENSE). `engine/data/hanja_ko.json` and
`engine/data/ja_kanji.txt` are derived from the Unicode Character Database
(Unihan); see [NOTICE](NOTICE).
