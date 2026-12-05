#!/bin/sh
# Usage: run.sh prompt | stop | tool. Runs run.py with the first working Python 3.8+.
#
# On Windows, python3 and python are often the Microsoft Store stubs: they print "Python was
# not found" and fail, so a plain "python3 ... || python ..." failed every hook even with a
# real Python installed elsewhere (py launcher, python.org or uv). Each candidate is tried
# quietly first; the hook never fails the host (run.py itself always exits 0).
#
# The Python found is remembered in the plugin's data folder: the tool hook runs after every
# tool call, and each failed candidate costs a process start (about 0.4 s for the whole search
# on Windows, against 0.1 s for one Python).
set +aCeu
here=$(dirname -- "$0")
event=$1
dir=${CLAUDE_PLUGIN_DATA:-${PLUGIN_DATA:-$HOME/.pure-language}}
cache=$dir/python-path

if [ -f "$cache" ]; then
  exe= arg=
  { IFS= read -r exe; IFS= read -r arg; } <"$cache" 2>/dev/null
  if [ -n "$exe" ] && [ -f "$exe" ]; then
    if [ -n "$arg" ]; then exec "$exe" "$arg" "$here/run.py" "$event"; fi
    exec "$exe" "$here/run.py" "$event"
  fi
fi

try() {
  "$@" -c 'import sys; sys.exit(sys.version_info < (3, 8))' </dev/null >/dev/null 2>&1 || return 1
  exe=$(command -v -- "$1" 2>/dev/null) || exe=$1
  case $exe in /*|[A-Za-z]:*) ;; *) exe= ;; esac   # a path only, never a shell function or alias
  if [ -n "$exe" ] && mkdir -p "$dir" 2>/dev/null; then
    printf '%s\n%s\n' "$exe" "${2-}" >"$cache.$$" 2>/dev/null && mv -f "$cache.$$" "$cache" 2>/dev/null
  fi
  exec "$@" "$here/run.py" "$event"
}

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
  if [ -z "$PLUGIN_ROOT" ] && [ ! -e "$dir/no-python-told" ] && mkdir -p "$dir" 2>/dev/null \
      && : >"$dir/no-python-told" 2>/dev/null; then
    printf '%s\n' '{"systemMessage":"pure-language: no working Python 3.8+ was found (python3, python, py), so its language checks are off. Install Python or put it on PATH, then start a new session."}'
  else
    printf '{}\n'
  fi
fi
exit 0
