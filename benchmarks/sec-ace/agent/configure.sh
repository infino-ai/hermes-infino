#!/usr/bin/env bash
# The settings every agent starts with.
set -euo pipefail
set_() { hermes config set "$@" > /dev/null; }

# Model: high reasoning, through OpenRouter. Claude models are served by Anthropic (answer.sh lifts that for others).
set_ model.provider openrouter
set_ provider_routing.order '["anthropic"]'
set_ agent.reasoning_effort high

# Only the Infino tools and the agent's own terminal, files and code. No web.
set_ tools.tool_search.enabled off
hermes tools disable web browser delegation cronjob image_gen vision tts > /dev/null

# Some answers are access keys from the logs, which Hermes would otherwise mask.
set_ security.redact_secrets false

# Infino: long-session context, saved sessions, and the ask tool.
set_ context.engine infino
set_ INFINO_EMBED_TRANSCRIPTS on
set_ mcp_servers.infino.connect_timeout 120
set_ mcp_servers.infino.supports_parallel_tool_calls true
set_ mcp_servers.infino.env.INFINO_FLEET_API_KEY '${INFINO_API_KEY}'
set_ mcp_servers.infino.env.INFINO_MCP_ASK yes
sed -i 's/^\( *INFINO_MCP_ASK:\).*/\1 "1"/' ~/.hermes/config.yaml   # the tools need it as text
grep -q '^ *INFINO_MCP_ASK: "1"$' ~/.hermes/config.yaml

# The plugin's embedding model, so the agent needs no download when it runs.
python3 -m venv /tmp/hf && /tmp/hf/bin/pip install -q huggingface_hub
/tmp/hf/bin/python - <<'PY'
from huggingface_hub import hf_hub_download
for f in ("tokenizer.json", "config.json", "tokenizer_config.json", "special_tokens_map.json", "onnx/model.onnx"):
    hf_hub_download("Xenova/all-MiniLM-L6-v2", f)
PY
rm -rf /tmp/hf
