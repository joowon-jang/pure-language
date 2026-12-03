#!/bin/sh
# Usage: run.sh prompt | stop. Runs run.py with the first working Python 3.8+.
#
# On Windows, python3 and python are often the Microsoft Store stubs: they print "Python was
# not found" and fail, so a plain "python3 ... || python ..." failed every hook even with a
# real Python installed elsewhere (py launcher, python.org or uv). Each candidate is tried
# quietly first; the hook never fails the host (run.py itself always exits 0).
set +aCeu
here=$(dirname -- "$0")

try() {
  "$@" -c 'import sys; sys.exit(sys.version_info < (3, 8))' </dev/null >/dev/null 2>&1 || return 1
  exec "$@" "$here/run.py" "$event"
}

event=$1
try python3
try python
try py -3
# Windows installs that are not on PATH (python.org, uv), newest name last in each folder
for p in "$HOME"/AppData/Local/Programs/Python/Python3*/python.exe \
         "$HOME"/.local/bin/python3.*.exe "$HOME"/.local/bin/python3.exe \
         /c/Python3*/python.exe "/c/Program Files"/Python3*/python.exe; do
  [ -f "$p" ] && try "$p"
done

# No Python: say so once (Stop's output is shown in Claude Code; Codex expects JSON there).
if [ "$event" = stop ]; then
  dir=${CLAUDE_PLUGIN_DATA:-${PLUGIN_DATA:-$HOME/.pure-language}}
  if [ -z "$PLUGIN_ROOT" ] && [ ! -e "$dir/no-python-told" ] && mkdir -p "$dir" 2>/dev/null \
      && : >"$dir/no-python-told" 2>/dev/null; then
    printf '%s\n' '{"systemMessage":"pure-language: no working Python 3.8+ was found (python3, python, py), so its language checks are off. Install Python or put it on PATH, then start a new session."}'
  else
    printf '{}\n'
  fi
fi
exit 0
