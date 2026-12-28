# Hermes with the Infino plugin, set up for the benchmark. Holds no keys, questions or answers.
FROM node:22-bookworm

RUN apt-get update -qq && apt-get install -y -qq python3 python3-venv git curl jq ripgrep xz-utils procps \
 && useradd -m -s /bin/bash agent
USER agent
ENV HOME=/home/agent PATH=/home/agent/.local/bin:/usr/local/bin:/usr/bin:/bin
WORKDIR /home/agent

RUN curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --non-interactive --skip-browser
RUN curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/main/install.sh | bash -s -- --yes --no-login --name analyst

# The Infino tools at a fixed commit.
ARG INFINO_MCP_COMMIT=06cda1a
RUN git clone -q https://github.com/infino-ai/infino-mcp.git /tmp/infino-mcp && cd /tmp/infino-mcp \
 && git checkout -q $INFINO_MCP_COMMIT && npm ci --silent && npm run build --silent \
 && cp -r dist/. ~/.hermes/infino-client/node_modules/@infino-ai/mcp-server/dist/ && rm -rf /tmp/infino-mcp

COPY --chown=agent configure.sh answer.sh /home/agent/
RUN bash configure.sh && mkdir -p work
ENV HF_HUB_OFFLINE=1
