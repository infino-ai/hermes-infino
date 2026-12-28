#!/usr/bin/env bash
# Install hermes-infino, the Infino plugin for Hermes Agent, in one step:
#
#   curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
#
# It checks what the plugin needs (Hermes, Node.js, git, disk space, the
# network), installs the Infino tools and the plugin, points Hermes at them,
# and asks for your name. Running it again changes nothing that is already
# right. Works on macOS, Linux and Windows (inside WSL).
#
# Options (after `bash -s --` when piped from curl):
#   --name NAME     your full name, as teammates see it on your memories
#                   (default: the one set before, else $USER)
#   --yes           ask nothing; take every default (for scripts and CI)
#   --login         sign in to Infino at the end (`hermes infino login`)
#   --no-login      do not offer to sign in
#   --ref REF       install the plugin from this branch, tag or commit SHA
#                   (default: main, following its updates)
#   --uninstall     remove the plugin, the Infino tools and their settings;
#                   the local database stays unless you add --purge
#   --purge         with --uninstall, also delete $HERMES_HOME/infino
#                   (this machine's copy of memory, conversations, traces)
#   -h, --help      show this help
#
# Environment: HERMES_HOME (default ~/.hermes), INFINO_AUTHOR (as --name).

set -euo pipefail

# What the plugin is tested with, and what it installs. Kept in step with the
# README's install steps.
MIN_HERMES="0.22.6"
TESTED_HERMES="1.0.6"
MIN_NODE="22.19.0"
MCP_SERVER_PACKAGE="@infino-ai/mcp-server@0.31.0"
# The package that cut long text into chunks before the server did.
OLD_CHUNKER_PACKAGE="@infino-ai/code-context"
# Disk the install needs: the plugin's Python dependencies (the engine,
# onnxruntime, pyarrow), the Infino tools, and the embedding model (~90 MB).
MIN_FREE_MB=1024
HERMES_INSTALLER="https://hermes-agent.nousresearch.com/install.sh"
REPO_URL="https://github.com/infino-ai/hermes-infino"
PLUGIN_NAME="infino"
MCP_NAME="infino"

HERMES_HOME="${HERMES_HOME:-$HOME/.hermes}"
CLIENT_DIR="$HERMES_HOME/infino-client"
TOOLS_JS="$CLIENT_DIR/node_modules/@infino-ai/mcp-server/dist/index.js"
CLIENT_JS="$CLIENT_DIR/node_modules/@infino-ai/mcp-server/dist/cli.js"

NAME="${INFINO_AUTHOR:-}"
ASSUME_YES=false
LOGIN=ask
REF=""
REF_LABEL=""
UNINSTALL=false
PURGE=false
# Written when this installer installs Hermes without its setup (choosing a
# model), and removed once `hermes setup` finishes: a run that dies before the
# setup leaves it, so the next run still offers the setup.
SETUP_PENDING="$HERMES_HOME/.infino-hermes-setup-pending"
# How long to wait for Apple's Command Line Tools to install (seconds).
CLT_WAIT_S=900

# -- output ---------------------------------------------------------------------

if [ -t 1 ]; then
    BOLD=$'\033[1m'; RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'; RESET=$'\033[0m'
else
    BOLD=""; RED=""; GREEN=""; YELLOW=""; RESET=""
fi

columns() {
    local c="${COLUMNS:-}"
    if [ -z "$c" ] && [ -t 1 ]; then c="$(tput cols 2>/dev/null || true)"; fi
    case "$c" in ''|*[!0-9]*) c=80 ;; esac
    [ "$c" -lt 40 ] && c=40
    echo "$c"
}

# say TEXT: print TEXT wrapped to the terminal's width (80 columns off a terminal).
say() { printf '%s\n' "$*" | fold -s -w "$(columns)"; }
step() { printf '%s\n' "${BOLD}==> $*${RESET}" | fold -s -w "$(columns)"; }
ok() { printf '%s\n' "${GREEN}ok${RESET}  $*" | fold -s -w "$(columns)"; }
warn() { printf '%s\n' "${YELLOW}warning${RESET}  $*" | fold -s -w "$(columns)" >&2; }
die() { printf '%s\n' "${RED}error${RESET}  $*" | fold -s -w "$(columns)" >&2; exit 1; }

usage() {
    cat <<'USAGE'
Install hermes-infino, the Infino plugin for Hermes Agent.

  curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh | bash
  curl -fsSL .../install.sh | bash -s -- [options]

Options:
  --name NAME   your full name, as teammates see it on your memories
                (default: the one set before, else $USER)
  --yes         ask nothing; take every default (for scripts and CI)
  --login       sign in to Infino at the end (hermes infino login)
  --no-login    do not offer to sign in
  --ref SHA     install the plugin at this commit (40 hex characters),
                pinned there (default: the latest on main, not pinned)
  --uninstall   remove the plugin, the Infino tools and their settings;
                the local database stays unless you add --purge
  --purge       with --uninstall, also delete $HERMES_HOME/infino
  -h, --help    show this help

Environment: HERMES_HOME (default ~/.hermes), INFINO_AUTHOR (as --name).
USAGE
}

# -- asking -----------------------------------------------------------------------

# The terminal to ask on: piped from curl, this script's stdin is the script.
HAVE_TTY=false
if [ -r /dev/tty ] && [ -w /dev/tty ] && (exec </dev/tty) 2>/dev/null; then HAVE_TTY=true; fi

can_ask() { [ "$ASSUME_YES" = false ] && [ "$HAVE_TTY" = true ]; }

# ask QUESTION DEFAULT: the answer read from the terminal; DEFAULT without one.
ask() {
    local answer=""
    if can_ask; then
        printf '%s' "$1" >/dev/tty
        IFS= read -r answer </dev/tty || answer=""
    fi
    [ -n "$answer" ] && printf '%s' "$answer" || printf '%s' "$2"
}

# yes QUESTION DEFAULT(y|n): whether the answer is yes.
yes_to() {
    local answer
    answer="$(ask "$1" "$2")"
    case "$answer" in y|Y|yes|YES|Yes) return 0 ;; *) return 1 ;; esac
}

# -- arguments --------------------------------------------------------------------

while [ $# -gt 0 ]; do
    case "$1" in
        --name) [ $# -ge 2 ] || die "--name needs a value"; NAME="$2"; shift 2 ;;
        --name=*) NAME="${1#--name=}"; shift ;;
        --yes|-y) ASSUME_YES=true; shift ;;
        --login) LOGIN=yes; shift ;;
        --no-login) LOGIN=no; shift ;;
        --ref) [ $# -ge 2 ] || die "--ref needs a value"; REF="$2"; shift 2 ;;
        --ref=*) REF="${1#--ref=}"; shift ;;
        --uninstall) UNINSTALL=true; shift ;;
        --purge) PURGE=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option: $1 (see --help)" ;;
    esac
done
[ "$PURGE" = true ] && [ "$UNINSTALL" = false ] && die "--purge goes with --uninstall"
# A branch or tag name is resolved to its commit once git and the network are
# checked (resolve_ref): Hermes installs a pinned plugin only from a SHA.
case "$REF" in
    *[!A-Za-z0-9._/-]*) die "--ref takes a branch, a tag or a commit SHA, not '$REF'" ;;
esac
# Hermes clones the repository's default branch and installs this folder of
# it, or the commit --ref names.
PLUGIN_URL="$REPO_URL/tree/main/hermes_infino"

# -- versions ---------------------------------------------------------------------

# version_of TEXT: the first x.y.z in TEXT.
version_of() { printf '%s' "$1" | grep -Eo '[0-9]+\.[0-9]+\.[0-9]+' | head -n 1; }

# at_least VERSION MINIMUM: whether VERSION >= MINIMUM (x.y.z, numerically).
at_least() {
    local IFS=.
    # shellcheck disable=SC2206
    local a=($1) b=($2) i
    for i in 0 1 2; do
        [ "${a[i]:-0}" -gt "${b[i]:-0}" ] && return 0
        [ "${a[i]:-0}" -lt "${b[i]:-0}" ] && return 1
    done
    return 0
}

# -- the platform -------------------------------------------------------------------

detect_platform() {
    case "$(uname -s)" in
        Darwin) PLATFORM="macOS $(sw_vers -productVersion 2>/dev/null || true)" ;;
        Linux)
            if grep -qi microsoft /proc/version 2>/dev/null || [ -n "${WSL_DISTRO_NAME:-}" ]; then
                PLATFORM="Windows (WSL${WSL_DISTRO_NAME:+, $WSL_DISTRO_NAME})"
                case "$PWD" in /mnt/[a-z]/*) warn "you are in a Windows folder ($PWD); Hermes runs best from your WSL home." ;; esac
            else
                PLATFORM="Linux"
            fi ;;
        MINGW*|MSYS*|CYGWIN*)
            die "this installer runs on macOS, Linux, or Windows inside WSL. On Windows, open a WSL terminal (wsl --install, if you have none) and run it there." ;;
        *) die "unsupported system: $(uname -s). The plugin runs on macOS, Linux and Windows (WSL)." ;;
    esac
    ok "system: $PLATFORM ($(uname -m))"
}

# -- Hermes -----------------------------------------------------------------------

find_hermes() {
    HERMES="$(command -v hermes 2>/dev/null || true)"
    if [ -z "$HERMES" ] && [ -x "$HOME/.local/bin/hermes" ]; then HERMES="$HOME/.local/bin/hermes"; fi
    [ -n "$HERMES" ]
}

# The profile Hermes would pick by itself, when it is not $HERMES_HOME's: a
# sticky `hermes profile use <name>` (active_profile in the Hermes root), which
# Hermes follows unless told a profile or HERMES_HOME names one. Empty otherwise.
sticky_profile() {
    local name=""
    [ "$(basename "$(dirname "$HERMES_HOME")")" = profiles ] && return 0
    [ -f "$HERMES_HOME/active_profile" ] && name="$(tr -d '[:space:]' < "$HERMES_HOME/active_profile")"
    [ "$name" = default ] || printf '%s' "$name"
}

# Hermes, run on $HERMES_HOME's profile, the one every path here is under: told
# the default profile when another one is sticky, so the plugin, the config and
# the files are all one profile's.
run_hermes() {
    if [ -n "$(sticky_profile)" ]; then "$HERMES" -p default "$@"; else "$HERMES" "$@"; fi
}

# Says so when the profile acted on is not the one Hermes has active.
note_profile() {
    local sticky
    sticky="$(sticky_profile)"
    [ -z "$sticky" ] || warn "Hermes's active profile is '$sticky'; this acts on the default profile ($HERMES_HOME). For '$sticky', run this again with HERMES_HOME=$HERMES_HOME/profiles/$sticky."
}

ensure_hermes() {
    if ! find_hermes; then
        say "Hermes Agent is not installed (no \`hermes\` on PATH or in ~/.local/bin)."
        if yes_to "Install it now with its installer ($HERMES_INSTALLER)? [Y/n] " y; then
            cache_sudo_for_libatomic
            # --non-interactive: on a terminal, the Hermes installer would otherwise
            # run `hermes setup` and its other questions here, in the middle of this
            # install; setup runs at the end instead (setup_hermes). The two
            # questions it asks before that are asked here first (check_mac_git,
            # cache_sudo_for_libatomic).
            curl -fsSL "$HERMES_INSTALLER" | bash -s -- --non-interactive \
                || die "the Hermes installer failed; see its output above."
            mkdir -p "$HERMES_HOME" && : > "$SETUP_PENDING"
            export PATH="$HOME/.local/bin:$PATH"
            find_hermes || die "Hermes installed, but \`hermes\` is not on PATH. Open a new terminal and run this again."
        else
            die "install Hermes first: curl -fsSL $HERMES_INSTALLER | bash"
        fi
    fi
    local line version
    line="$(run_hermes --version 2>/dev/null | head -n 1 || true)"
    version="$(version_of "$line")"
    [ -n "$version" ] || die "could not tell which Hermes this is (\`hermes --version\` said: ${line:-nothing})."
    at_least "$version" "$MIN_HERMES" \
        || die "Hermes $version is older than $MIN_HERMES, the oldest the plugin supports. Run \`hermes update\`, then this again."
    note_profile
    if ! at_least "$TESTED_HERMES" "$version"; then
        warn "Hermes $version is newer than the newest release the plugin is tested on ($TESTED_HERMES)."
    fi
    ok "Hermes $version ($HERMES)"
}

# -- Node.js ----------------------------------------------------------------------

# The Node that runs the Infino tools: Hermes's own (in $HERMES_HOME/tools),
# else one on PATH, at least MIN_NODE.
find_node() {
    NODE=""
    local candidate version
    # One path per line, read whole: $HERMES_HOME may hold spaces.
    # shellcheck disable=SC2012  # Hermes's tool folders have no newlines in their names
    while IFS= read -r candidate; do
        [ -n "$candidate" ] && [ -x "$candidate" ] || continue
        version="$(version_of "$("$candidate" --version 2>/dev/null || true)")"
        if [ -n "$version" ] && at_least "$version" "$MIN_NODE"; then
            NODE="$candidate"; NODE_VERSION="$version"; return 0
        fi
    done <<EOF
$(ls -d "$HERMES_HOME"/tools/node-*/bin/node 2>/dev/null | sort -r)
$(command -v node 2>/dev/null || true)
EOF
    return 1
}

ensure_node() {
    if ! find_node; then
        say "No Node.js $MIN_NODE or newer found (the Infino tools need it)."
        if run_hermes pm --help >/dev/null 2>&1; then
            say "Asking Hermes to install its Node (hermes pm install node)..."
            run_hermes pm install node </dev/null || true
        fi
        find_node || die "install Node.js $MIN_NODE or newer (https://nodejs.org), or run \`hermes pm install node\`, then this again."
    fi
    NPM="$(dirname "$NODE")/npm"
    [ -x "$NPM" ] || NPM="$(command -v npm 2>/dev/null || true)"
    [ -n "$NPM" ] || die "found Node at $NODE but no npm beside it or on PATH."
    PATH="$(dirname "$NODE"):$PATH"
    export PATH
    ok "Node.js $NODE_VERSION ($NODE)"
}

# -- everything else ----------------------------------------------------------------

check_tools() {
    local missing=() tool
    for tool in git curl df awk; do command -v "$tool" >/dev/null 2>&1 || missing+=("$tool"); done
    [ ${#missing[@]} -eq 0 ] || die "missing: ${missing[*]}. Install them with your package manager, then run this again."
    check_mac_git
    ok "git, curl"
}

git_runs() { git --version >/dev/null 2>&1; }

# macOS's git comes with Apple's Command Line Tools. Without them /usr/bin/git
# is a stub that passes `command -v git` but does not run, and the Hermes
# installer, run without questions, stops. On a terminal, start Apple's
# installer and wait for it, as the Hermes installer does when it may ask.
check_mac_git() {
    [ "$(uname -s)" = Darwin ] || return 0
    xcode-select -p >/dev/null 2>&1 && git_runs && return 0
    can_ask || die "git needs Apple's Command Line Tools. Run \`xcode-select --install\`, then this again."
    say "git needs Apple's Command Line Tools: click Install in the macOS dialog and accept the license."
    xcode-select --install >/dev/null 2>&1 || true
    local waited=0
    until xcode-select -p >/dev/null 2>&1 && git_runs; do
        [ "$waited" -lt "$CLT_WAIT_S" ] \
            || die "the Command Line Tools did not finish installing. Run \`xcode-select --install\`, then this again."
        sleep 5
        waited=$((waited + 5))
    done
    ok "Apple's Command Line Tools"
}

# Hermes's Node links libatomic.so.1, absent on minimal Debian and RHEL hosts.
# The Hermes installer installs it with `sudo -n`, so cache sudo's password now,
# while there is a terminal to type it on; run without questions, it does not ask.
cache_sudo_for_libatomic() {
    [ "$(uname -s)" = Linux ] && can_ask && [ "$(id -u)" -ne 0 ] || return 0
    command -v sudo >/dev/null 2>&1 || return 0
    ldd --version 2>&1 | grep -qi musl && return 0
    { ldconfig -p 2>/dev/null || /sbin/ldconfig -p 2>/dev/null; } | grep -q 'libatomic\.so\.1' && return 0
    say "Node.js needs libatomic.so.1; sudo may ask for your password to install it."
    sudo -v </dev/tty || warn "sudo failed; if Node.js fails, install libatomic (Debian/Ubuntu: libatomic1) and run this again."
}

check_disk() {
    mkdir -p "$HERMES_HOME"
    local free_kb
    free_kb="$(df -Pk "$HERMES_HOME" | awk 'NR==2 {print $4}')"
    case "$free_kb" in ''|*[!0-9]*) warn "could not tell how much disk is free under $HERMES_HOME"; return 0 ;; esac
    [ $((free_kb / 1024)) -ge "$MIN_FREE_MB" ] \
        || die "only $((free_kb / 1024)) MB free under $HERMES_HOME; the plugin needs about $MIN_FREE_MB MB."
    ok "disk: $((free_kb / 1024)) MB free under $HERMES_HOME"
}

check_network() {
    local url
    # One small page each: PyPI's whole index (pypi.org/simple/) is ~50 MB, which
    # a 20-second check cannot fetch on an ordinary connection.
    for url in https://registry.npmjs.org/ https://github.com/ https://pypi.org/simple/pip/; do
        curl -fsS -o /dev/null --max-time 20 "$url" \
            || die "cannot reach $url, which the install downloads from. Check the network or proxy, then run this again."
    done
    ok "network: npm, GitHub and PyPI answer"
}

install_tools() {
    step "Installing the Infino tools ($MCP_SERVER_PACKAGE)"
    mkdir -p "$CLIENT_DIR"
    "$NPM" install --prefix "$CLIENT_DIR" --no-audit --no-fund --loglevel=error \
        "$MCP_SERVER_PACKAGE" </dev/null \
        || die "npm could not install the Infino tools; see its output above."
    [ -f "$TOOLS_JS" ] && [ -f "$CLIENT_JS" ] || die "npm finished, but $TOOLS_JS or $CLIENT_JS is missing."
    ok "Infino tools in $CLIENT_DIR"
}

# resolve_ref: REF as a commit SHA, from a branch or tag name if it is one.
resolve_ref() {
    [ -n "$REF" ] || return 0
    if printf '%s' "$REF" | grep -Eq '^[0-9a-f]{40}$'; then REF_LABEL="commit $REF"; return 0; fi
    local sha
    sha="$(git ls-remote "$REPO_URL" "refs/heads/$REF" "refs/tags/$REF^{}" "refs/tags/$REF" 2>/dev/null \
        | awk 'NR==1 {print $1}')"
    printf '%s' "$sha" | grep -Eq '^[0-9a-f]{40}$' \
        || die "--ref $REF is no branch, tag or 40-character commit SHA of $REPO_URL"
    REF_LABEL="$REF ($sha)"
    REF="$sha"
}

# pinned: whether the installed plugin is pinned to a commit (an earlier --ref).
pinned() {
    local meta="$HERMES_HOME/plugins/.install-metadata.json"
    [ -f "$meta" ] && grep -A4 "\"$PLUGIN_NAME\"" "$meta" | grep -q '"pinned": true'
}

install_plugin() {
    local args=(plugins install "$PLUGIN_URL" --enable --yes-deps) from="the latest on main"
    resolve_ref
    if [ -n "$REF" ]; then
        args+=(--ref "$REF"); from="${REF_LABEL:-commit $REF}"
    elif [ -d "$HERMES_HOME/plugins/$PLUGIN_NAME" ] && pinned; then
        # Hermes keeps a pin on a reinstall without --ref, so a plugin an earlier
        # --ref pinned would stay on that commit. Removed first, it installs from
        # main and follows its updates again; its data and settings stay.
        step "Unpinning the plugin (an earlier --ref pinned it to a commit)"
        run_hermes plugins remove "$PLUGIN_NAME" </dev/null || die "Hermes could not remove the pinned plugin."
    fi
    if [ -d "$HERMES_HOME/plugins/$PLUGIN_NAME" ]; then
        step "Updating the plugin (installed already: reinstalling $from)"
        args+=(--force)
    else
        step "Installing the plugin ($from)"
    fi
    run_hermes "${args[@]}" </dev/null || die "Hermes could not install the plugin; see its output above."
    ok "plugin $PLUGIN_NAME installed and made the memory provider"
}

configure_tools() {
    step "Pointing Hermes at the Infino tools"
    run_hermes config set "mcp_servers.$MCP_NAME.command" hermes </dev/null >/dev/null
    run_hermes config set "mcp_servers.$MCP_NAME.args" '["infino", "mcp"]' </dev/null >/dev/null
    run_hermes config set "mcp_servers.$MCP_NAME.env.INFINO_TOOLS" "$TOOLS_JS" </dev/null >/dev/null
    run_hermes config set "mcp_servers.$MCP_NAME.env.INFINO_CLIENT" "$CLIENT_JS" </dev/null >/dev/null
    run_hermes config set "mcp_servers.$MCP_NAME.connect_timeout" 120 </dev/null >/dev/null
    run_hermes config set "mcp_servers.$MCP_NAME.supports_parallel_tool_calls" true </dev/null >/dev/null
    ok "mcp_servers.$MCP_NAME set in $(run_hermes config path 2>/dev/null || echo 'the Hermes config')"
}

# What the agent gets from Infino: the tools' whole descriptions up front, its
# earlier turns from Infino in long sessions, and sessions found by meaning.
configure_agent() {
    step "Setting Hermes up to work from Infino"
    run_hermes config set tools.tool_search.enabled off </dev/null >/dev/null
    run_hermes config set context.engine infino </dev/null >/dev/null
    run_hermes config set INFINO_EMBED_TRANSCRIPTS on </dev/null >/dev/null
    ok "tool search off, Infino as the context engine, INFINO_EMBED_TRANSCRIPTS on (applies to tables made from now on)"
}

# The name set before (in the profile's .env), if any.
current_name() {
    local env_file="$HERMES_HOME/.env" line
    [ -f "$env_file" ] || return 0
    line="$(grep -E '^INFINO_AUTHOR=' "$env_file" | tail -n 1 || true)"
    line="${line#INFINO_AUTHOR=}"
    line="${line%\"}"; line="${line#\"}"; line="${line%\'}"; line="${line#\'}"
    printf '%s' "$line"
}

set_name() {
    step "Saying who you are"
    local default
    default="$(current_name)"
    [ -n "$default" ] || default="${USER:-$(id -un 2>/dev/null || echo me)}"
    if [ -z "$NAME" ]; then
        say "Teammates read each other's memories, and each memory names its author."
        NAME="$(ask "Your full name [$default]: " "$default")"
    fi
    run_hermes config set INFINO_AUTHOR "$NAME" </dev/null >/dev/null
    ok "memories from this profile are by \"$NAME\" (change it: hermes config set INFINO_AUTHOR \"Your Name\")"
}

check_install() {
    step "Checking the install"
    if run_hermes infino status </dev/null >/dev/null 2>&1; then
        ok "\`hermes infino status\` runs"
    else
        warn "\`hermes infino status\` failed; run it to see why."
    fi
}

signed_in() { [ -f "$HERMES_HOME/infino/credentials.json" ]; }

# Hermes's own setup (which model to use), for a Hermes this run installed:
# last, once the plugin is in, so nothing it starts stops this install halfway.
# Hermes's setup, when this installer installed Hermes without it (now or on an
# earlier run that stopped before it), and then its gateway service question,
# as the Hermes installer would have asked them. Declined, it is not offered again.
setup_hermes() {
    [ -f "$SETUP_PENDING" ] && can_ask || return 0
    step "Setting up Hermes"
    if ! yes_to "Hermes is not set up yet. Choose a model now (\`hermes setup\`)? [Y/n] " y; then
        rm -f "$SETUP_PENDING"
        return 0
    fi
    if run_hermes setup </dev/tty; then
        rm -f "$SETUP_PENDING"
        run_hermes gateway install --if-missing </dev/tty \
            || warn "the gateway service was not installed; run \`hermes gateway install\` to install it."
    else
        warn "Hermes setup did not finish; run \`hermes setup\` to choose a model."
    fi
}

offer_login() {
    if signed_in; then ok "already signed in to Infino"; return 0; fi
    case "$LOGIN" in
        no) return 0 ;;
        ask) can_ask || return 0
             yes_to "Sign in to Infino now, to share memory with your team? (later: hermes infino login) [y/N] " n || return 0 ;;
        yes) [ "$HAVE_TTY" = true ] || { warn "--login needs a terminal; run \`hermes infino login\` from one."; return 0; } ;;
    esac
    run_hermes infino login </dev/tty || warn "not signed in; run \`hermes infino login\` to try again."
    return 0
}

# -- install and uninstall ------------------------------------------------------------

install() {
    step "Checking what the plugin needs"
    detect_platform
    check_tools
    check_disk
    check_network
    ensure_hermes
    ensure_node
    install_tools
    install_plugin
    configure_tools
    configure_agent
    # An earlier install kept the chunker in a package of its own. INFINO_CLIENT
    # names it until configure_tools runs, so remove it only afterwards.
    if [ -d "$CLIENT_DIR/node_modules/$OLD_CHUNKER_PACKAGE" ]; then
        "$NPM" uninstall --prefix "$CLIENT_DIR" --no-audit --no-fund --loglevel=error \
            "$OLD_CHUNKER_PACKAGE" </dev/null \
            || warn "could not remove $OLD_CHUNKER_PACKAGE from $CLIENT_DIR; it is unused and safe to delete."
    fi
    set_name
    check_install
    offer_login
    setup_hermes
    echo
    say "${BOLD}Done.${RESET} Start Hermes with \`hermes\`. The first start downloads the embedding model in the background (about 90 MB, once)."
    signed_in || say "Everything stays on this machine until you sign in: \`hermes infino login\`."
    [ ! -f "$SETUP_PENDING" ] || say "Next: run \`hermes setup\` to choose a model; Hermes was installed without its setup."
}

uninstall() {
    step "Uninstalling hermes-infino"
    find_hermes || warn "no \`hermes\` found: removing only the files this installer made."
    note_profile
    if ! can_ask && [ "$ASSUME_YES" = false ]; then
        die "there is no terminal to confirm on; add --yes to uninstall without asking."
    fi
    if [ "$ASSUME_YES" = false ] && ! yes_to "Remove the Infino plugin, the Infino tools and their settings? [y/N] " n; then
        say "Nothing was removed."; exit 0
    fi
    if [ -n "${HERMES:-}" ] && signed_in; then
        if can_ask && yes_to "Sign out of Infino first, revoking this machine's key? [Y/n] " y; then
            run_hermes infino logout </dev/tty || warn "could not sign out; the key may still work. Revoke it in the Infino console."
        else
            warn "still signed in: the key in $HERMES_HOME/infino/credentials.json keeps working. Run \`hermes infino logout\` first, or revoke it in the Infino console."
        fi
    fi
    if [ -n "${HERMES:-}" ]; then
        if [ -d "$HERMES_HOME/plugins/$PLUGIN_NAME" ]; then
            run_hermes plugins remove "$PLUGIN_NAME" </dev/null || warn "Hermes could not remove the plugin."
        fi
        run_hermes config unset "mcp_servers.$MCP_NAME" </dev/null >/dev/null 2>&1 || true
        run_hermes config unset INFINO_AUTHOR </dev/null >/dev/null 2>&1 || true
        # What configure_agent set, back to Hermes's defaults: without the plugin there is no infino engine.
        for key in context.engine tools.tool_search.enabled INFINO_EMBED_TRANSCRIPTS; do
            run_hermes config unset "$key" </dev/null >/dev/null 2>&1 || true
        done
    fi
    rm -rf "$CLIENT_DIR"
    rm -f "$SETUP_PENDING"
    ok "plugin, Infino tools ($CLIENT_DIR) and their settings removed"
    if [ "$PURGE" = true ]; then
        if [ "$ASSUME_YES" = true ] || yes_to "Delete $HERMES_HOME/infino, this machine's copy of memory, conversations and traces? This cannot be undone. [y/N] " n; then
            rm -rf "$HERMES_HOME/infino"
            ok "deleted $HERMES_HOME/infino"
        fi
    elif [ -d "$HERMES_HOME/infino" ]; then
        say "This machine's database stays in $HERMES_HOME/infino (add --purge to delete it)."
    fi
}

main() {
    if [ "$UNINSTALL" = true ]; then uninstall; else install; fi
}

# Last, so bash has read the whole script before anything runs: piped from
# curl, the script is this shell's stdin.
main
