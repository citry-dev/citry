"""
Let a trial reach only listed hosts, and log every request it makes.

This is the trial's egress proxy: the one path for its outgoing traffic.
A trial container sits on a Docker network with no route to the internet. The
proxy container is the only one on that network that can also reach the
internet, so every connection a trial makes to the outside passes through
this mitmproxy add-on. It sorts each allowed host into one of two groups:

- **Tunnel hosts** (the Anthropic API). The proxy passes the encrypted bytes
  through untouched, so it never sees the login token Claude Code sends.
  These hosts refuse requests meant for other sites (checked by hand against
  api.anthropic.com when this list was written).
- **Inspected hosts** (documentation sites). The proxy decrypts the traffic
  with a certificate authority it creates for this one trial, and lets a
  request through only when its TLS server name, its ``Host`` header and the
  host the client asked to connect to are all the same listed host. Some
  documentation sites share a content delivery network with
  ``raw.githubusercontent.com``, and that network picks the site from the
  ``Host`` header, so checking the connection's host name alone would let a
  trial read GitHub through an allowed documentation host.

Every decision is appended as one JSON line to the log file the harness names,
and the public certificate of this trial's authority is copied next to it so
the harness can add it to the trial's trust store.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from mitmproxy import ctx, http

if TYPE_CHECKING:
    from mitmproxy.addonmanager import Loader
    from mitmproxy.tls import ClientHelloData

HTTPS_PORT = 443
BLOCKED_BODY = b"Blocked by the egress proxy.\n"


def normalize(host: str | None) -> str:
    """Compare host names the way DNS does: case-insensitive, without a final dot."""
    return (host or "").strip().lower().rstrip(".")


def host_of(authority: str | None) -> str:
    """Drop the port from a ``Host`` header value. An IPv6 address keeps its brackets."""
    value = normalize(authority)
    if value.startswith("["):
        return value.split("]", 1)[0] + "]"
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def split_list(value: str) -> frozenset[str]:
    return frozenset(normalize(item) for item in value.split(",") if item.strip())


class Egress:
    """Apply the trial's host allowlist and write the request log."""

    def __init__(self) -> None:
        self.tunnel: frozenset[str] = frozenset()
        self.inspect: frozenset[str] = frozenset()
        self.log_path: Path | None = None

    def load(self, loader: Loader) -> None:
        loader.add_option("egress_tunnel", str, "", "Comma-separated hosts passed through without decryption")
        loader.add_option("egress_inspect", str, "", "Comma-separated hosts decrypted and checked per request")
        loader.add_option("egress_log", str, "", "File that receives one JSON line per decision")

    def configure(self, updated: set[str]) -> None:
        self.tunnel = split_list(ctx.options.egress_tunnel)
        self.inspect = split_list(ctx.options.egress_inspect)
        self.log_path = Path(ctx.options.egress_log) if ctx.options.egress_log else None

    def write(self, record: dict[str, object]) -> None:
        record = {"time": datetime.now(timezone.utc).isoformat(), **record}
        line = json.dumps(record, sort_keys=True)
        if self.log_path is None:
            print(line, flush=True)
            return
        with self.log_path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")

    def running(self) -> None:
        # The authority exists once the proxy runs; publishing its certificate
        # last tells the harness the proxy is ready for the trial.
        if self.log_path is not None:
            confdir = Path(ctx.options.confdir).expanduser()
            target = self.log_path.parent / "proxy-ca.pem"
            temporary = target.with_suffix(".tmp")
            shutil.copyfile(confdir / "mitmproxy-ca-cert.pem", temporary)
            self.write({"event": "listening", "tunnel": sorted(self.tunnel), "inspect": sorted(self.inspect)})
            temporary.replace(target)

    def http_connect(self, flow: http.HTTPFlow) -> None:
        """Refuse a tunnel to any host or port outside the allowlist."""
        host = normalize(flow.request.host)
        port = flow.request.port
        if port == HTTPS_PORT and host in self.tunnel | self.inspect:
            self.write({"event": "connect", "decision": "allowed", "host": host, "port": port})
            return
        self.write({"event": "connect", "decision": "denied", "host": host, "port": port, "reason": "not-listed"})
        flow.response = http.Response.make(403, BLOCKED_BODY, {"Content-Type": "text/plain"})

    def tls_clienthello(self, data: ClientHelloData) -> None:
        """Pass a tunnel host's traffic through only when its TLS name matches."""
        address = data.context.server.address
        host = normalize(address[0]) if address else ""
        sni = normalize(data.client_hello.sni)
        if host in self.tunnel and sni == host:
            data.ignore_connection = True
            self.write({"event": "tunnel", "decision": "allowed", "host": host, "sni": sni})
        # Anything else is decrypted, and `request` refuses it unless it is an
        # inspected host whose names all agree.

    def request(self, flow: http.HTTPFlow) -> None:
        """Let a decrypted request through only when every name agrees."""
        address = flow.server_conn.address
        connected = normalize(address[0]) if address else ""
        sni = normalize(flow.client_conn.sni)
        header = host_of(flow.request.host_header)
        # An HTTP/1 request line may carry a full URL. The proxy forwards that
        # URL as written, so its host must agree with the others too.
        authority = flow.request.authority
        reason = None
        if flow.request.scheme != "https":
            # Plain HTTP is not needed: every allowed host serves HTTPS.
            reason = "not-https"
        elif connected not in self.inspect:
            reason = "not-inspected-host"
        elif sni != connected:
            reason = "tls-name-mismatch"
        elif header != connected or normalize(flow.request.host) != connected:
            reason = "host-header-mismatch"
        elif authority and host_of(authority) != connected:
            reason = "authority-mismatch"
        record: dict[str, object] = {
            "event": "request",
            "method": flow.request.method,
            "host": connected,
            "sni": sni,
            "host_header": header,
            "authority": authority[:300],
            "url": flow.request.pretty_url[:2000],
        }
        if reason is not None:
            self.write({**record, "decision": "denied", "reason": reason})
            flow.response = http.Response.make(403, BLOCKED_BODY, {"Content-Type": "text/plain"})
            flow.metadata["egress_logged"] = True
            return
        flow.metadata["egress_record"] = record

    def response(self, flow: http.HTTPFlow) -> None:
        # The record is written once the status and size are known.
        record = flow.metadata.get("egress_record")
        if record is None or flow.metadata.get("egress_logged"):
            return
        length = len(flow.response.raw_content or b"") if flow.response else 0
        status = flow.response.status_code if flow.response else None
        self.write({**record, "decision": "allowed", "status": status, "bytes": length})

    def error(self, flow: http.HTTPFlow) -> None:
        # The request passed the checks; the connection to the site then failed.
        record = flow.metadata.get("egress_record")
        if record is not None:
            self.write({**record, "decision": "allowed", "error": str(flow.error)[:300]})


addons = [Egress()]
