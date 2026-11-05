FROM node:22-bookworm-slim
ARG CODEX_VERSION=0.165.0
LABEL org.openai.codex.version=${CODEX_VERSION}
RUN npm install --global --no-audit --no-fund --loglevel=verbose \
    --fetch-retries=1 --fetch-timeout=30000 "@openai/codex@${CODEX_VERSION}"
# Codex's pid-managed app-server uses ps to identify its background process.
RUN apt-get update && apt-get install --yes --no-install-recommends procps \
    && rm -rf /var/lib/apt/lists/*
# The official Node image already supplies the unprivileged `node` user (uid 1000).
USER node
CMD ["codex"]
