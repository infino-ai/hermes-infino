#!/usr/bin/env bash
# In the container: one agent answers the question in /out/question.txt.
# Writes answer.txt, seconds.txt, the session (state.db) and, last, exit_code.txt.
H=~/.hermes
set_() { hermes config set "$@" > /dev/null; }
set_ model.default "$MODEL"
touch $H/.env && chmod 600 $H/.env
case "$MODEL" in
  claude-*) set_ model.provider anthropic
            grep -q '^ANTHROPIC_API_KEY=' $H/.env || printf 'ANTHROPIC_API_KEY=%s\n' "$ANTHROPIC_API_KEY" >> $H/.env ;;
  anthropic/*) set_ model.provider openrouter     # Claude through OpenRouter: served by Anthropic only
            set_ provider_routing.order '["anthropic"]' ;;
  *)        set_ model.provider openrouter
            set_ provider_routing.order '[]' ;;
esac
unset ANTHROPIC_API_KEY
set_ INFINO_AUTHOR "$AUTHOR"
set_ mcp_servers.infino.env.INFINO_FLEET_URL "$INFINO_URL"
set_ mcp_servers.infino.env.INFINO_FLEET_TEAM_DATABASE "$DATABASE"
grep -q '^INFINO_API_KEY=' $H/.env || printf 'INFINO_API_KEY=%s\n' "$INFINO_API_KEY" >> $H/.env
unset INFINO_API_KEY

cd ~/work
log=$H/logs/mcp-stderr.log
before=$(stat -c %s $log 2>/dev/null || echo 0)
start=$(date +%s)
timeout 1200 hermes chat -Q --max-turns 30 --query-file /out/question.txt > /out/answer.txt 2> /out/stderr.txt
code=$?
echo $(($(date +%s) - start)) > /out/seconds.txt

# An answer counts only if the agent had the Infino tools.
tail -c +$((before + 1)) $log 2>/dev/null | grep -q "agent tools: on, ask: on" || { echo "the Infino tools did not start" >> /out/stderr.txt; code=90; }

# The session has to reach Infino, where the rest of the team reads it.
for try in 1 2 3; do hermes infino sync > /out/sync.txt 2>&1 && saved=yes && break; sleep 5; done
[ "${saved:-}" = yes ] || { echo "the session could not be saved to Infino, see sync.txt" >> /out/stderr.txt; code=91; }
python3 -c "import sqlite3; sqlite3.connect('$H/state.db').backup(sqlite3.connect('/out/state.db'))"
echo $code > /out/exit_code.txt
