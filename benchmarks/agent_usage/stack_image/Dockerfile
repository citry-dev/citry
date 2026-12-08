# Images for the first round: one shared base and one image per stack.
#
# `run.py build` assembles the build context in a temporary directory with
# only this file, record_versions.py and four generated requirement files:
#
#   shared-requirements.txt  pins that both starters' requirements.lock hold
#                            with the same version (Django, pytest, Playwright,
#                            ruff, pyright and the other shared checkers)
#   grader-requirements.txt  the acceptance suite's own pins, for the hidden
#                            checks' separate environment
#   django.lock, citry.lock  each starter's requirements.lock
#
# Both stack images build FROM the `base` stage, so the two sides share one
# layer with Python, Claude Code, Chromium and the shared checkers. Each stack
# stage adds only its own starter's packages.

# The same public base images as image/Dockerfile; see there for why these
# Node.js and pip versions.
FROM node:22.23.4-bookworm-slim@sha256:de170b39439eb0e5a3444ad7d60b015614a381e10fecae2e30ec9e735122f38d AS node
FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254 AS base

ENV DEBIAN_FRONTEND=noninteractive \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/opt/playwright \
    HOME=/home/agent

COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=node /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
# libatomic1: the Node.js that Playwright 1.65 bundles needs it on arm64.
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl git libatomic1 ripgrep \
    && rm -rf /var/lib/apt/lists/*
# Pinned because the start-event allowlist (claude_allowlist.json) lists the
# tools and commands of this exact version. DISABLE_AUTOUPDATER keeps the
# installer from fetching a newer build.
RUN DISABLE_AUTOUPDATER=1 npm install --global @anthropic-ai/claude-code@2.1.327 \
    && npm cache clean --force

RUN python -m pip install --no-cache-dir \
        "https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"

# The hidden checks run from their own environment, the same on both sides,
# so neither starter's packages can change the test runner. Its Playwright is
# the version both starters pin, so the one Chromium below serves both.
COPY grader-requirements.txt shared-requirements.txt /opt/agent-eval/
RUN python -m venv /opt/grader \
    && PIP_USE_DEPRECATED=legacy-certs /opt/grader/bin/python -m pip install --no-cache-dir \
        -r /opt/agent-eval/grader-requirements.txt \
    && /opt/grader/bin/python -m pip check \
    && /opt/grader/bin/python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* \
    && chmod -R a+rX /opt/playwright

RUN PIP_USE_DEPRECATED=legacy-certs python -m pip install --no-cache-dir \
        -r /opt/agent-eval/shared-requirements.txt \
    && python -m pip check

RUN groupadd --gid 1000 agent \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /bin/bash agent \
    && mkdir -p /workspace /home/agent \
    && chown -R agent:agent /workspace /home/agent
COPY record_versions.py /opt/agent-eval/record_versions.py
RUN python /opt/agent-eval/record_versions.py base
USER agent
WORKDIR /workspace
CMD ["sleep", "infinity"]

# Each stack installs only its own starter's lock on top of the shared base.
FROM base AS django
USER root
COPY django.lock /opt/agent-eval/requirements.lock
RUN PIP_USE_DEPRECATED=legacy-certs python -m pip install --no-cache-dir -r /opt/agent-eval/requirements.lock \
    && python -m pip check \
    && python /opt/agent-eval/record_versions.py django
USER agent

FROM base AS citry
USER root
COPY citry.lock /opt/agent-eval/requirements.lock
RUN PIP_USE_DEPRECATED=legacy-certs python -m pip install --no-cache-dir -r /opt/agent-eval/requirements.lock \
    && python -m pip check \
    && python /opt/agent-eval/record_versions.py citry
USER agent
