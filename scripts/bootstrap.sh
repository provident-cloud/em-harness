#!/usr/bin/env bash
# em-harness installer. Safe to re-run.
#
#   scripts/bootstrap.sh [--yes] [--no-search] [--no-plugin] [--dev] [--home PATH] [--python VER]
#   scripts/bootstrap.sh --update [--yes] [--no-search] [--no-plugin]   (what `emh self-update` runs)
#   scripts/bootstrap.sh --uninstall [--purge-home] [--yes]
#
# Installs `emh` with uv, creates the instance home and store, sets up local
# semantic search (Ollama + nomic-embed-text) and the Claude Code plugin.
# --dev adds the clone's .venv, the test suite and the git hooks.
# It never asks for or writes credential values.
set -euo pipefail

REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PLUGIN_ID="em-harness@em-harness"
MARKETPLACE="em-harness"
YES=0 SEARCH=1 PLUGIN=1 DEV=0 UPDATE=0 UNINSTALL=0 PURGE=0
HOME_DIR="" PY="3.12" EMH="" DEGRADED=""
LOG="${TMPDIR:-/tmp}"
LOG="${LOG%/}/em-harness-bootstrap.log"

ok()   { printf '[ok]   %s\n' "$*"; }
skip() { printf '[skip] %s\n' "$*"; }
warn() { printf '[warn] %s\n' "$*"; DEGRADED="${DEGRADED}  - $*
"; }
fail() { printf '[fail] %s\n' "$*" >&2; printf '       log: %s\n' "$LOG" >&2; exit 1; }
step() { printf '\n== %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }
quiet() { "$@" >>"$LOG" 2>&1; }

usage() { sed -n '2,11p' "$0" | sed 's/^# \{0,1\}//'; }

confirm() {  # confirm "question": yes with --yes, no without a terminal
  [ "$YES" = 1 ] && return 0
  [ -t 0 ] || return 1
  printf '%s [y/N] ' "$1"
  read -r answer || return 1
  case $answer in y|Y|yes|Yes|YES) return 0 ;; *) return 1 ;; esac
}

emhc() {  # emh, with --home when one was given
  if [ -n "$HOME_DIR" ]; then "$EMH" --home "$HOME_DIR" "$@"; else "$EMH" "$@"; fi
}

while [ $# -gt 0 ]; do
  case $1 in
    -y|--yes) YES=1 ;;
    --no-search) SEARCH=0 ;;
    --no-plugin) PLUGIN=0 ;;
    --dev) DEV=1 ;;
    --update) UPDATE=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --purge-home) PURGE=1 ;;
    --home) [ $# -ge 2 ] || { echo "--home needs a path" >&2; exit 2; }; HOME_DIR=$2; shift ;;
    --home=*) HOME_DIR=${1#--home=} ;;
    --python) [ $# -ge 2 ] || { echo "--python needs a version" >&2; exit 2; }; PY=$2; shift ;;
    --python=*) PY=${1#--python=} ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
  shift
done
if [ "$PURGE" = 1 ] && [ "$UNINSTALL" = 0 ]; then
  echo "--purge-home only goes with --uninstall" >&2
  exit 2
fi
if [ -n "$HOME_DIR" ]; then
  case $HOME_DIR in \~|\~/*) HOME_DIR="$HOME${HOME_DIR#\~}" ;; esac
fi

# ------------------------------------------------------------------ 0. guards

case $(uname -s) in
  Darwin) OS=mac ;;
  Linux) OS=linux ;;
  *) echo "[fail] unsupported system $(uname -s). On Windows, use WSL." >&2; exit 1 ;;
esac
[ "$(id -u)" -ne 0 ] || { echo "[fail] do not run this as root; it installs into your own home directory" >&2; exit 1; }
[ -f "$REPO/.claude-plugin/marketplace.json" ] || { echo "[fail] $REPO is not an em-harness clone" >&2; exit 1; }
: >"$LOG" 2>/dev/null || LOG=/dev/null

# --------------------------------------------------------------- uninstall

paths_home() {  # the home line of `emh paths` (read in full: no early exit under pipefail)
  "$1" paths 2>/dev/null | awk '$1 == "home" && !done { sub(/^home +/, ""); print; done = 1 }'
}

home_path() {  # the instance home emh resolves, or --home
  if [ -n "$HOME_DIR" ]; then printf '%s\n' "$HOME_DIR"; return; fi
  local exe=""
  if have emh; then exe=$(command -v emh)
  elif have uv && [ -x "$(uv tool dir --bin 2>/dev/null)/emh" ]; then exe="$(uv tool dir --bin)/emh"
  fi
  [ -z "$exe" ] || paths_home "$exe"
}

uninstall() {
  step "Uninstall"
  local home
  home=$(home_path || true)
  if [ "$PURGE" = 1 ]; then
    if [ -z "$home" ] || [ ! -d "$home" ]; then
      fail "no instance home found to purge; pass --home PATH"
    fi
    if [ ! -d "$home/config" ] && [ ! -d "$home/store" ]; then
      fail "$home does not look like an instance home (no config/ or store/); nothing was removed"
    fi
    [ -t 0 ] || fail "--purge-home asks you to type the path, so it needs a terminal; nothing was removed"
    echo "This deletes $home: config, store, notes and private 1:1 notes. It cannot be undone."
    echo "Back it up first if unsure:  emh backup --to <a folder outside it>"
    printf 'Type the full path to delete it: '
    local typed=""
    read -r typed || true
    [ "$typed" = "$home" ] || fail "the path did not match; nothing was removed"
  fi

  if [ "$PLUGIN" = 0 ]; then
    skip "Claude Code plugin (--no-plugin)"
  elif have claude; then
    local plugins markets
    plugins=$(claude plugin list --json 2>/dev/null || true)
    markets=$(claude plugin marketplace list --json 2>/dev/null || true)
    if grep -q "\"$PLUGIN_ID\"" <<<"$plugins"; then
      if quiet claude plugin uninstall "$PLUGIN_ID" --scope user; then ok "plugin $PLUGIN_ID removed"
      else warn "could not remove $PLUGIN_ID; in Claude Code: /plugin uninstall $PLUGIN_ID"; fi
    else
      skip "plugin $PLUGIN_ID not installed"
    fi
    if grep -q "\"name\": *\"$MARKETPLACE\"" <<<"$markets"; then
      if quiet claude plugin marketplace remove "$MARKETPLACE"; then ok "marketplace $MARKETPLACE removed"
      else warn "could not remove marketplace $MARKETPLACE; in Claude Code: /plugin marketplace remove $MARKETPLACE"; fi
    else
      skip "marketplace $MARKETPLACE not added"
    fi
  else
    skip "Claude Code CLI not found; in Claude Code: /plugin uninstall $PLUGIN_ID"
  fi

  local tools=""
  ! have uv || tools=$(uv tool list 2>/dev/null || true)
  if grep -q '^em-harness ' <<<"$tools"; then
    if quiet uv tool uninstall em-harness; then ok "emh removed (uv tool)"
    else warn "uv tool uninstall em-harness failed"; fi
  else
    skip "emh not installed as a uv tool"
  fi

  local pointer="${XDG_CONFIG_HOME:-$HOME/.config}/em-harness/home"
  if [ -f "$pointer" ]; then
    rm -f "$pointer"
    rmdir "$(dirname "$pointer")" 2>/dev/null || true
    ok "removed the home pointer $pointer"
  fi

  if [ "$PURGE" = 1 ]; then
    rm -rf -- "$home"
    ok "deleted the instance home $home"
  elif [ -n "$home" ]; then
    skip "kept your instance home $home (delete it with --uninstall --purge-home)"
  fi
  echo
  echo "Left in place: this clone ($REPO), Ollama and its model."
  echo "  Remove the model:  ollama rm nomic-embed-text"
  echo "  Remove Ollama:     brew uninstall ollama  (or your platform's package manager)"
  if [ -n "$DEGRADED" ]; then
    printf '\nFinished with warnings:\n%s' "$DEGRADED"
  fi
  exit 0
}

[ "$UNINSTALL" = 0 ] || uninstall

# ---------------------------------------------------------- 1. prerequisites

step "Prerequisites"
have git || fail "git is required (macOS: xcode-select --install; Linux: your package manager)"
ok "git"
if have uv; then
  ok "uv $(uv --version 2>/dev/null | awk '{print $2}')"
else
  if have brew; then
    confirm "uv (the Python installer) is missing. Install it with Homebrew?" || fail "uv is required: https://docs.astral.sh/uv/"
    quiet brew install uv || fail "brew install uv failed"
  else
    have curl || fail "curl is needed to install uv"
    confirm "uv (the Python installer) is missing. Install it into ~/.local/bin (no sudo)?" || fail "uv is required: https://docs.astral.sh/uv/"
    curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh >>"$LOG" 2>&1 || fail "the uv installer failed"
    export PATH="$HOME/.local/bin:$PATH"
  fi
  have uv || fail "uv installed but is not on PATH"
  ok "uv installed"
fi

if [ "$SEARCH" = 1 ] && [ "$UPDATE" = 0 ] && [ "$YES" = 0 ]; then
  echo "Local semantic search adds a few hundred MB of packages and a ~270 MB embedding model (Ollama + nomic-embed-text)."
  confirm "Set up semantic search?" || SEARCH=0
fi

# --------------------------------------------------------------------- 2. emh

step "emh"
spec="$REPO"
[ "$SEARCH" = 0 ] || spec="${REPO}[search]"
reinstall=""
[ "$UPDATE" = 0 ] || reinstall="--reinstall"
if quiet uv tool install --force $reinstall --editable --python "$PY" "$spec"; then
  ok "emh installed from $REPO (Python $PY$([ "$SEARCH" = 1 ] && echo ', with search'))"
elif [ "$SEARCH" = 1 ] && quiet uv tool install --force $reinstall --editable --python "$PY" "$REPO"; then
  warn "the search extra (chromadb) did not install; emh works and search uses the file store"
else
  fail "uv tool install failed"
fi

BIN=$(uv tool dir --bin)
EMH="$BIN/emh"
[ -x "$EMH" ] || fail "emh is missing from $BIN after the install"
case ":$PATH:" in
  *":$BIN:"*) ok "$BIN is on PATH" ;;
  *)
    export PATH="$BIN:$PATH"
    if confirm "Add $BIN to PATH in your shell profile (uv tool update-shell)?"; then
      if quiet uv tool update-shell; then ok "added $BIN to PATH; new terminals will find emh"
      else warn "uv tool update-shell failed; add $BIN to PATH yourself"; fi
    else
      warn "$BIN is not on PATH; add it so new terminals find emh"
    fi
    ;;
esac
found=$(command -v emh || true)
if [ -n "$found" ] && [ "$found" != "$EMH" ]; then
  warn "another emh comes first on PATH ($found); this install is $EMH"
fi
ok "$("$EMH" --version)"

# ------------------------------------------------------------ 3. home + store

step "Instance home and store"
if ! out=$(emhc setup 2>&1); then
  printf '%s\n' "$out"
  fail "emh setup failed"
fi
printf '%s\n' "$out"
case $out in *"[warn]"*) DEGRADED="${DEGRADED}  - instance home: see the [warn] line above
" ;; esac
if [ -n "$HOME_DIR" ]; then HOME_PATH=$(paths_home emhc); else HOME_PATH=$(paths_home "$EMH"); fi

# ------------------------------------------------------------------ 4. search

ollama_up() { curl -sf -m 5 "$1/api/tags" >/dev/null 2>&1; }

ollama_app() {
  [ "$OS" = mac ] || return 1
  [ -d /Applications/Ollama.app ] || [ -d "$HOME/Applications/Ollama.app" ]
}

install_ollama() {
  if [ "$OS" = mac ]; then
    if ! have brew; then
      warn "Ollama is not installed and Homebrew is missing; get it from https://ollama.com/download, then re-run"
      return 1
    fi
    confirm "Install Ollama with Homebrew?" || { warn "Ollama not installed; search needs it (https://ollama.com/download)"; return 1; }
    quiet brew install ollama || { warn "brew install ollama failed"; return 1; }
  else
    if ! confirm "Install Ollama with its official script (uses sudo)?"; then
      warn "Ollama not installed; search needs it (https://ollama.com/download)"
      return 1
    fi
    if ! sudo -n true 2>/dev/null && [ ! -t 0 ]; then
      warn "installing Ollama needs sudo with a password; run: curl -fsSL https://ollama.com/install.sh | sh"
      return 1
    fi
    curl -fsSL https://ollama.com/install.sh | sh >>"$LOG" 2>&1 || { warn "the Ollama install script failed"; return 1; }
  fi
  ok "Ollama installed"
}

start_ollama() {
  if [ "$OS" = mac ]; then
    if ollama_app && quiet open -a Ollama; then ok "started the Ollama app"; return 0; fi
    if have brew && brew list --formula ollama >/dev/null 2>&1 && quiet brew services start ollama; then
      ok "started Ollama (brew services; starts at login)"; return 0
    fi
  elif have systemctl && grep -q '^ollama\.service' <<<"$(systemctl list-unit-files ollama.service 2>/dev/null || true)"; then
    if systemctl is-active --quiet ollama 2>/dev/null || quiet sudo -n systemctl start ollama; then
      ok "Ollama service running"; return 0
    fi
  fi
  if ! have ollama; then
    warn "cannot start Ollama: no ollama command; start it yourself, then run: emh setup --pull-model"
    return 1
  fi
  nohup ollama serve >>"${LOG%.log}-ollama.log" 2>&1 &
  warn "started 'ollama serve' in the background; it stops when you log out (start it at login to keep search working)"
}

setup_search() {
  local url waited
  url=$(emhc config get search.url 2>/dev/null) || url="http://localhost:11434"
  case $url in
    http://localhost|http://localhost:*|http://127.0.0.1|http://127.0.0.1:*|"http://[::1]"*) ;;
    *)
      if quiet emhc setup --check --only search; then ok "embedding server at $url works"
      else warn "embedding server at $url (not local) failed the check; run: emh setup --check --only search"; fi
      return 0 ;;
  esac
  if ollama_up "$url"; then
    ok "Ollama is running at $url"
  else
    if ! have ollama && ! ollama_app; then install_ollama || return 0; fi
    start_ollama || return 0
    waited=0
    while ! ollama_up "$url"; do
      if [ "$waited" -ge 30 ]; then
        warn "Ollama did not answer at $url within 30s; start it, then run: emh setup --pull-model"
        return 0
      fi
      sleep 1
      waited=$((waited + 1))
    done
    ok "Ollama is running at $url"
  fi
  if out=$(emhc setup --pull-model 2>&1); then
    printf '%s\n' "$out"
  else
    printf '%s\n' "$out" >>"$LOG"
    warn "could not pull the embedding model; run: emh setup --pull-model"
    return 0
  fi
  if quiet emhc setup --check --only search; then ok "semantic search works (one test embedding)"
  else warn "the search check failed; run: emh setup --check --only search"; fi
}

step "Semantic search"
if [ "$SEARCH" = 0 ]; then
  skip "search (--no-search; re-run without it to add search later)"
elif [ "$UPDATE" = 1 ]; then
  skip "search server setup (--update keeps what is there)"
else
  setup_search
fi

# ------------------------------------------------------------------ 5. plugin

plugin_fallback() {
  echo "       In Claude Code, run:"
  echo "         /plugin marketplace add $REPO"
  echo "         /plugin install $PLUGIN_ID"
}

setup_plugin() {
  if ! have claude; then
    warn "Claude Code CLI not found; add the plugin from inside Claude Code"
    plugin_fallback
    return 0
  fi
  local installed=0 plugins markets
  plugins=$(claude plugin list --json 2>/dev/null || true)
  markets=$(claude plugin marketplace list --json 2>/dev/null || true)
  if grep -q "\"id\": *\"$PLUGIN_ID\"" <<<"$plugins"; then installed=1; fi
  if [ "$UPDATE" = 1 ]; then
    if [ "$installed" = 0 ]; then skip "plugin not installed; nothing to update"; return 0; fi
    if quiet claude plugin marketplace update "$MARKETPLACE" && quiet claude plugin update "$PLUGIN_ID" --scope user; then
      ok "plugin $PLUGIN_ID updated; restart open Claude Code sessions"
    else
      warn "plugin update failed; in Claude Code: /plugin marketplace update $MARKETPLACE"
    fi
    return 0
  fi
  if grep -q "\"name\": *\"$MARKETPLACE\"" <<<"$markets"; then
    ok "marketplace $MARKETPLACE (already added)"
  elif quiet claude plugin marketplace add "$REPO" --scope user; then
    ok "marketplace $MARKETPLACE added from $REPO"
  else
    warn "could not add the plugin marketplace"
    plugin_fallback
    return 0
  fi
  if [ "$installed" = 1 ]; then
    ok "plugin $PLUGIN_ID (already installed)"
  elif quiet claude plugin install "$PLUGIN_ID" --scope user; then
    ok "plugin $PLUGIN_ID installed; restart open Claude Code sessions to load it"
  else
    warn "could not install the plugin"
    plugin_fallback
  fi
}

step "Claude Code plugin"
if [ "$PLUGIN" = 0 ]; then skip "plugin (--no-plugin)"; else setup_plugin; fi

# --------------------------------------------------------------------- 6. dev

if [ "$DEV" = 1 ] && [ "$UPDATE" = 0 ]; then
  step "Development"
  git -C "$REPO" config core.hooksPath tools/hooks
  ok "git hooks (leak check) enabled"
  quiet uv venv --allow-existing --python "$PY" "$REPO/.venv" || fail "uv venv failed"
  extras="dev"
  [ "$SEARCH" = 0 ] || extras="dev,search"
  if quiet uv pip install --python "$REPO/.venv/bin/python" -e "${REPO}[$extras]"; then
    ok "$REPO/.venv with [$extras]"
  elif quiet uv pip install --python "$REPO/.venv/bin/python" -e "${REPO}[dev]"; then
    warn "$REPO/.venv without the search extra"
  else
    fail "could not install the dev environment"
  fi
  if confirm "Run the test suite now?"; then
    if (cd "$REPO" && .venv/bin/python -m pytest -q >>"$LOG" 2>&1); then ok "tests pass"
    else warn "tests failed; run: cd $REPO && .venv/bin/python -m pytest -q"; fi
  fi
fi

# ------------------------------------------------------------------ 7. finish

step "Check"
if ! emhc setup --check --only core; then
  fail "the install check failed (see the table above)"
fi
if cmp -s "$HOME_PATH/config/harness.yaml" "$REPO/src/em_harness/examples/config/harness.yaml"; then
  skip "emh doctor (the config is still the example; run it after editing)"
else
  emhc doctor || true
fi

echo
if [ -n "$DEGRADED" ]; then
  printf 'Installed, with warnings:\n%s' "$DEGRADED"
  echo "Log: $LOG"
else
  echo "Installed."
fi
if [ "$UPDATE" = 0 ]; then
  cat <<EOF

Next:
  1. Edit $HOME_PATH/config/harness.yaml
     (credentials are references such as env:NAME, never values)
  2. emh config validate
  3. emh collect
  4. In Claude Code, say "doctor"
EOF
fi
