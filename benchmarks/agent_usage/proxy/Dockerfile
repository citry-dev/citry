# The egress proxy runs in its own small image, so the trial image does not
# need mitmproxy and a trial cannot change the proxy. It shares the trial
# image's pinned Python base.
FROM python:3.12-slim-bookworm@sha256:782412e85d0f0984994c290652577d4018aff08145c85b262bb63dc0c7522254

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOME=/home/egress

COPY requirements.lock /opt/egress-proxy/requirements.lock
# The same pip upgrade as the trial image (see image/Dockerfile): pip 26.2.2
# is the first whose certificate list drops the eMudhra (emSign) root.
RUN python -m pip install --no-cache-dir \
        "https://files.pythonhosted.org/packages/3f/06/3e4420302363fbb71be3c7f35ce042f54bfca330e3e66b3a2e3c4cca579f/pip-26.2.2-py3-none-any.whl#sha256=fd7f4dfa8190e014013b9f08f3e973f4e4c26ffd179a204895533a7254813a70"
# Every package is pinned with its hashes, so pip refuses any other file. See
# image/Dockerfile for why the legacy-certs setting is needed.
RUN PIP_USE_DEPRECATED=legacy-certs python -m pip install --no-cache-dir --require-hashes \
        -r /opt/egress-proxy/requirements.lock \
    && python -m pip check

COPY egress_addon.py /opt/egress-proxy/egress_addon.py
RUN groupadd --gid 1000 egress && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin egress

USER egress
WORKDIR /home/egress
