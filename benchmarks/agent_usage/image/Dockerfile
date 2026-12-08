# Immutable public base images keep the language runtimes stable between runs.
# Node.js 22.23.4 is the first 22.x whose bundled certificates drop emSign ECC
# Root CA - G3, so the npm downloads below do not trust it. Playwright downloads
# browsers with its own bundled Node.js 24.22.1, which drops that root too.
FROM node:22.23.4-bookworm-slim@sha256:de170b39439eb0e5a3444ad7d60b015614a381e10fecae2e30ec9e735122f38d AS node
FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    HOME=/home/agent \
    CODEX_HOME=/home/agent/.codex

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git ripgrep \
    && rm -rf /var/lib/apt/lists/* \
    && npm install --global @openai/codex@0.153.4 \
    && npm cache clean --force
# Claude Code ships a native binary per platform as an optional npm
# dependency; its install script links the one for this machine. A version is
# pinned because the start-event allowlist (claude_allowlist.json) lists the
# tools and commands of this exact version. DISABLE_AUTOUPDATER keeps the
# installer from fetching a newer build.
RUN DISABLE_AUTOUPDATER=1 npm install --global @anthropic-ai/claude-code@2.1.327 \
    && npm cache clean --force

# The context is this directory; only public package pins and this helper enter it.
COPY requirements.lock /opt/agent-eval/requirements.lock
# The base image's pip can be older than 26.2.2, the first pip whose own
# certificate list drops the affected eMudhra (emSign) root, so upgrade it before
# any other download. pip checks the #sha256 fragment itself, so this step is
# safe even on the older pip.
RUN python -m pip install --no-cache-dir \
        "https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"
# Debian bookworm's certificate list still holds that root, and pip 26.2.2 trusts
# that list as well as its own, so this install uses only pip's own list. The
# setting stays off the finished image: an agent's new virtual environment gets
# an older pip that would reject it.
RUN PIP_USE_DEPRECATED=legacy-certs python -m pip install --no-cache-dir -r /opt/agent-eval/requirements.lock \
    && python -m pip check \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip freeze > /opt/agent-eval/requirements.freeze.txt

COPY record_versions.py /opt/agent-eval/record_versions.py
RUN groupadd --gid 1000 agent \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /bin/bash agent \
    && mkdir -p /workspace /home/agent/.codex \
    && python /opt/agent-eval/record_versions.py \
    && chown -R agent:agent /workspace /home/agent \
    && chmod -R a+rX /opt/playwright

# Each run mounts its own workspace and authentication volume at runtime.
USER agent
WORKDIR /workspace
CMD ["sleep", "infinity"]
