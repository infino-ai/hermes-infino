#!/usr/bin/env bash
# Step 4: ask Hermes the question. Hermes, and for `cloud` the Infino plugin, are installed once by their own
# installers into runs/<run>/home, which is then kept as runs/<run>/home.tpl. Before each run, runs/<run>/home is
# made identical to it again (rsync --delete: only the files the last run changed or added are touched), in place:
# Hermes records its install's absolute paths and starts only from there. The settings (model, provider, keys, the
# Infino URL, database and ask switch) are written into that home once, when they change, not before every run.
#
#   files  Hermes on its own, over the mailbox as plain files (data/files/mailbox), with its own shell and file tools
#   cloud  Hermes with the plugin signed in to Infino Cloud, with infino_ask on, its memory on as shipped.
#
#   ANTHROPIC_API_KEY=... [RUNS=1] ./4_run.sh files <run>
#   ANTHROPIC_API_KEY=... INFINO_URL=... INFINO_API_KEY=... INFINO_DATABASE=acme [RUNS=1] ./4_run.sh cloud <run>
#
# Claude Opus 5.5 runs on the Anthropic key. For any other model, PROVIDER=openrouter OPENROUTER_API_KEY=... MODEL=...
#
# Each run's answer, time, state.db and logs go to runs/<run>/<setup>-<time>/.
set -euo pipefail
SETUP=${1:?files or cloud} RUN=${2:?name the run}
PROVIDER=${PROVIDER:-anthropic}
case $PROVIDER in
  anthropic) : "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY}"; MODEL=${MODEL:-claude-opus-5-5} ;;
  openrouter) : "${OPENROUTER_API_KEY:?set OPENROUTER_API_KEY}" "${MODEL:?name the OpenRouter model with MODEL=}" ;;
  *) echo "the provider is anthropic or openrouter" >&2; exit 1 ;;
esac
HERE=$(cd "$(dirname "$0")" && pwd)
DIR=$HERE/runs/$RUN
QUESTION="Where do we stand with Acme, and can we move forward?"
case $SETUP in
  files) [ -d "$HERE/data/files/mailbox" ] || { echo "run 3_prepare.py first" >&2; exit 1; } ;;
  cloud) : "${INFINO_URL:?set INFINO_URL}" "${INFINO_API_KEY:?set INFINO_API_KEY}" "${INFINO_DATABASE:?set INFINO_DATABASE}" ;;
  *) echo "the setup is files or cloud" >&2; exit 1 ;;
esac
mkdir -p "$DIR"
export GIT_TERMINAL_PROMPT=0

install() {  # Hermes by its installer, then for cloud the plugin by its own, into the home every run uses
  local home=$DIR/home
  rm -rf "$home" "$DIR/home.tpl"
  mkdir -p "$home"
  curl -fsSL https://hermes-agent.nousresearch.com/install.sh -o "$DIR/hermes-install.sh"
  HOME=$home bash "$DIR/hermes-install.sh" --non-interactive --skip-browser > "$DIR/hermes-install.log" 2>&1 \
    || { tail -n 30 "$DIR/hermes-install.log"; exit 1; }
  if [ "$PROVIDER" = anthropic ]; then  # Hermes's Anthropic provider is an optional extra
    HOME=$home PATH=$home/.local/bin:$PATH hermes pm install --extra anthropic >> "$DIR/hermes-install.log" 2>&1 \
      || { tail -n 30 "$DIR/hermes-install.log"; exit 1; }
  fi
  if [ "$SETUP" = cloud ]; then
    curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/refs/heads/main/install.sh -o "$DIR/infino-install.sh"
    HOME=$home PATH=$home/.local/bin:$PATH INFINO_AUTHOR="Marcus Reid" bash "$DIR/infino-install.sh" --yes --no-login \
      > "$DIR/infino-install.log" 2>&1 || { tail -n 30 "$DIR/infino-install.log"; exit 1; }
  fi
  cp -a "$home" "$DIR/home.tpl"
  touch "$DIR/home.tpl/.installed"
}
[ -f "$DIR/home.tpl/.installed" ] || install

configure() {  # the settings every run of this setup uses, written into runs/<run>/home, then kept in home.tpl
  local HOME=$DIR/home PATH=$DIR/home/.local/bin:$PATH
  local HH=$HOME/.hermes
  hermes --version | head -n 1 > "$HH/.bench-version"
  hermes config set model.default "$MODEL" > /dev/null
  hermes config set agent.reasoning_effort high > /dev/null
  hermes config set model.provider "$PROVIDER" > /dev/null
  : > "$HH/.env"; chmod 600 "$HH/.env"
  [ "$PROVIDER" = anthropic ] && printf 'ANTHROPIC_API_KEY=%s\n' "$ANTHROPIC_API_KEY" >> "$HH/.env"
  hermes config set tools.tool_search.enabled off > /dev/null
  if [ "$SETUP" = cloud ]; then
    hermes config set mcp_servers.infino.env.INFINO_FLEET_URL "$INFINO_URL" > /dev/null
    hermes config set mcp_servers.infino.env.INFINO_FLEET_TEAM_DATABASE "$INFINO_DATABASE" > /dev/null
    hermes config set mcp_servers.infino.env.INFINO_FLEET_API_KEY '${INFINO_API_KEY}' > /dev/null
    # infino_ask is offered only with INFINO_MCP_ASK set. The env block takes only text, and `hermes config set`
    # writes 1 as a number, so the key is set empty, then quoted.
    hermes config set mcp_servers.infino.env.INFINO_MCP_ASK "" > /dev/null
    sed -i -E "s/^( *INFINO_MCP_ASK: )(''|\"\")\$/\1\"1\"/" "$HH/config.yaml"
    grep -q '^ *INFINO_MCP_ASK: "1"$' "$HH/config.yaml" || { echo "INFINO_MCP_ASK was not set" >&2; exit 1; }
    printf 'INFINO_API_KEY=%s\n' "$INFINO_API_KEY" >> "$HH/.env"
    hermes infino status > "$DIR/status.txt" 2>&1 || { cat "$DIR/status.txt"; echo "the plugin isn't signed in" >&2; exit 1; }
  fi
}
# What the settings were written from; a change rewrites them once.
SETTINGS=$(printf '%s\n' "$SETUP" "$PROVIDER" "$MODEL" "${ANTHROPIC_API_KEY:-}" "${INFINO_URL:-}" "${INFINO_DATABASE:-}" \
  "${INFINO_API_KEY:-}" | sha256sum | cut -d' ' -f1)
if [ "$(cat "$DIR/home.tpl/.settings" 2>/dev/null)" != "$SETTINGS" ]; then
  rsync -a --delete "$DIR/home.tpl/" "$DIR/home/" || { echo "could not reset $DIR/home" >&2; exit 1; }
  configure
  echo "$SETTINGS" > "$DIR/home/.settings"
  rsync -a --delete "$DIR/home/" "$DIR/home.tpl/" || { echo "could not keep the settings in $DIR/home.tpl" >&2; exit 1; }
fi

for i in $(seq 1 "${RUNS:-1}"); do
  OUT=$DIR/$SETUP-$(date -u +%Y%m%d%H%M%S); mkdir -p "$OUT"
  rsync -a --delete "$DIR/home.tpl/" "$DIR/home/" || { echo "could not reset $DIR/home" >&2; exit 1; }
  export HOME=$DIR/home PATH=$DIR/home/.local/bin:$PATH
  HH=$HOME/.hermes
  cp "$HH/.bench-version" "$OUT/version.txt"; cat "$OUT/version.txt"
  if [ "$SETUP" = cloud ]; then
    cp "$DIR/status.txt" "$OUT/status.txt"
    ASKED=$QUESTION
    cd "$HERE"
  else
    # The one line Infino's plugin would otherwise tell it: where the data is.
    ASKED="Our Gmail and Slack export is in ./mailbox. $QUESTION"
    cd "$HERE/data/files"
  fi
  printf "%s\n" "$ASKED" > "$OUT/question.txt"
  T0=$SECONDS
  RC=0
  hermes chat -Q --max-turns "${MAX_TURNS:-60}" -q "$ASKED" > "$OUT/answer.txt" 2>&1 || RC=$?
  echo "$((SECONDS - T0))" > "$OUT/seconds.txt"
  # `hermes chat` starts a gateway that outlives it (it exits after 10 idle minutes) and keeps writing to the home.
  # Stop it, so its last writes are in state.db and the logs, and the next run's reset finds nothing still writing.
  hermes gateway stop > "$OUT/gateway-stop.txt" 2>&1 || { cat "$OUT/gateway-stop.txt"; echo "the gateway didn't stop" >&2; exit 1; }
  cd "$HERE"
  # Hermes keeps the tool calls and token usage in state.db.
  python3 -c "import sqlite3,sys; sqlite3.connect(sys.argv[1]).backup(sqlite3.connect(sys.argv[2]))" "$HH/state.db" "$OUT/state.db"
  cp -r "$HH/logs" "$OUT/hermes-logs" 2>/dev/null || true
  echo "== run $i: $OUT"
  cat "$OUT/answer.txt"
  [ "$RC" = 0 ] || { echo "Hermes exited with $RC: see $OUT" >&2; exit "$RC"; }
done
