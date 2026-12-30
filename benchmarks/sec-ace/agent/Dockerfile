# Hermes with the Infino plugin, set up for the benchmark. Holds no keys, questions or answers.
FROM node:22-bookworm

RUN apt-get update -qq && apt-get install -y -qq python3 python3-venv git curl jq ripgrep xz-utils procps \
 && useradd -m -s /bin/bash agent
USER agent
ENV HOME=/home/agent PATH=/home/agent/.local/bin:/usr/local/bin:/usr/bin:/bin
WORKDIR /home/agent

RUN curl -fsSL https://hermes-agent.nousresearch.com/install.sh | bash -s -- --non-interactive --skip-browser
RUN hermes pm install --extra anthropic
RUN curl -fsSL https://raw.githubusercontent.com/infino-ai/hermes-infino/main/install.sh | bash -s -- --yes --no-login --name analyst

COPY --chown=agent configure.sh answer.sh /home/agent/
RUN bash configure.sh && mkdir -p work
ENV HF_HUB_OFFLINE=1
