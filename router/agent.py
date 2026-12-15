#!/usr/bin/env python3
"""Single-node OpenNebula VR agent. Python 3.11+ standard library only."""

import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "0.72.1"
LEASE_SECONDS = 60
REGISTRATION_GRACE = 10
CONNECTION_ERRORS = frozenset(
    {
        "tls",
        "tls_hostname",
        "tls_trust",
        "tls_expired",
        "connect",
        "registration",
    }
)


class ConnectionFailure(Exception):
    """A bounded public error code, never a raw log line or credential."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class Agent:
    def __init__(self, c):
        self.c = c
        if not c["controller"].startswith("https://"):
            raise ValueError("HTTPS controller required")
        self.url = c["controller"].rstrip("/") + f"/api/routers/{c['router_id']}/sync"
        self.http = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            NoRedirect(),
            urllib.request.HTTPSHandler(
                context=ssl.create_default_context(cafile=c.get("controller_ca"))
            ),
        )
        self.local = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect()
        )
        self.runtime = Path(c["runtime"])
        self.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.path = self.runtime / "frpc.json"
        self.managed_file = self.runtime / "controller-frps.token"
        if self.managed_file.resolve() in (
            Path(c["frps_token_file"]).resolve(),
            Path(c["agent_key_file"]).resolve(),
        ):
            raise ValueError("Use separate local and runtime credential files")
        self.managed_file.unlink(missing_ok=True)
        self.managed_host = None
        self.token = Path(c["agent_key_file"]).read_text().strip()
        if len(self.token) < 32:
            raise ValueError("Agent key too short")
        self.password = secrets.token_hex(32)
        self.binary = c["binary"]
        ver = subprocess.check_output(
            [self.binary, "--version"], text=True, timeout=5
        ).strip()
        if ver != VERSION:
            raise ValueError("Expected frpc " + VERSION)
        self.proc = None
        self.expected = set()
        self.started = 0
        self.revision = ""
        self.error = ""
        self.last = 0

    def config(self, proxies):
        c = self.c
        if self.managed_host:
            server, port, _ = self.managed_host
            token_file = str(self.managed_file)
        else:
            server, port = c["server"], c["server_port"]
            token_file = c["frps_token_file"]
        tls = {"enable": True, "serverName": server}
        if c.get("frps_ca"):
            tls["trustedCaFile"] = c["frps_ca"]
        else:
            tls["useSystemCa"] = True
        clean = []
        for p in proxies:
            if not re.fullmatch(r"one-%d-[0-9]+" % c["router_id"], p["name"]):
                raise ValueError("Proxy identity")
            ip = ipaddress.IPv4Address(p["localIP"])
            if not any(ip in ipaddress.ip_network(n) for n in c["subnets"]):
                raise ValueError("Subnet outside local policy")
            if not 1 <= p["localPort"] <= 65535:
                raise ValueError("Invalid service port")
            # Never forward arbitrary fields, plugins or client settings from the network.
            rule = {k: p[k] for k in ("name", "type", "localIP", "localPort")}
            if (
                p["type"] in ("tcp", "udp")
                and c["port_min"] <= p["remotePort"] <= c["port_max"]
            ):
                rule["remotePort"] = p["remotePort"]
            elif p["type"] in ("http", "https") and c["domain_suffix"]:
                (host,) = p["customDomains"]
                if not re.fullmatch(
                    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\."
                    + re.escape(c["domain_suffix"]),
                    host,
                ):
                    raise ValueError("Invalid domain")
                rule["customDomains"] = [host]
            else:
                raise ValueError("Invalid type or public port")
            clean.append(rule)
        return dict(
            serverAddr=server,
            serverPort=port,
            loginFailExit=False,
            auth={
                "method": "token",
                "tokenSource": {"type": "file", "file": {"path": token_file}},
            },
            transport={"tls": tls},
            log={"level": "warn"},
            webServer=dict(
                addr="127.0.0.1",
                port=c["admin_port"],
                user="local",
                password=self.password,
            ),
            proxies=clean,
        )

    def admin(self, action):
        auth = base64.b64encode(("local:" + self.password).encode()).decode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.c['admin_port']}/api/" + action,
            headers={"Authorization": "Basic " + auth},
        )
        with self.local.open(req, timeout=3) as res:
            return res.read()

    def stop(self):
        self.stop_process()
        self.managed_host = None
        self.managed_file.unlink(missing_ok=True)

    def stop_process(self):
        self.revision = ""
        self.expected = set()
        self.started = 0
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(4)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            self.proc = None

    def verify_tls(self, server, port):
        """Use the same CA and peer name as frpc; never skip verification."""
        try:
            context = ssl.create_default_context(cafile=self.c.get("frps_ca"))
        except (OSError, ssl.SSLError):
            raise ConnectionFailure("tls_trust") from None
        try:
            with socket.create_connection((server, port), timeout=4) as raw:
                # FRP's optional TLS first byte, also accepted by the server's
                # standard FRP TLS listener. This probe never sends a token.
                raw.sendall(b"\x17")
                with context.wrap_socket(raw, server_hostname=server):
                    pass
        except ssl.SSLCertVerificationError as exc:
            code = (
                "tls_hostname"
                if exc.verify_code in (62, 64)
                else "tls_expired"
                if exc.verify_code in (9, 10)
                else "tls_trust"
            )
            raise ConnectionFailure(code) from None
        except ssl.SSLError:
            raise ConnectionFailure("tls") from None
        except OSError:
            raise ConnectionFailure("connect") from None

    def report(self):
        status = {}
        if self.proc is not None:
            if self.proc.poll() is not None:
                self.stop()
                self.error = "apply"
            else:
                try:
                    for group in json.loads(self.admin("status")).values():
                        for p in group:
                            status[p["name"]] = (
                                "error"
                                if p.get("err")
                                else "running"
                                if p["status"] == "running"
                                else "pending"
                            )
                    missing = self.expected - status.keys()
                    self.error = ""
                    if (
                        missing
                        and time.monotonic() - self.started >= REGISTRATION_GRACE
                    ):
                        # A live web API with an empty status is not a successful
                        # FRP login. Keep its retrying process and report failure.
                        if missing == self.expected:
                            endpoint = self.managed_host
                            server, port = (
                                endpoint[:2]
                                if endpoint
                                else (self.c["server"], self.c["server_port"])
                            )
                            try:
                                self.verify_tls(server, port)
                            except ConnectionFailure as exc:
                                self.error = exc.code
                            else:
                                self.error = "registration"
                        status.update({name: "error" for name in missing})
                    else:
                        status.update({name: "pending" for name in missing})
                except (ValueError, KeyError, TypeError, OSError):
                    if time.monotonic() - self.started >= REGISTRATION_GRACE:
                        self.error = "status"
                    status = {name: "pending" for name in self.expected}
        return dict(
            version=VERSION,
            revision=self.revision,
            member_id=self.c["member_id"],
            server=self.c["server"],
            server_port=self.c["server_port"],
            status=status,
            error=self.error,
        )

    def endpoint(self, spec):
        server = spec["server"]
        host = spec.get("frp_host")
        if host is None:
            if server != self.c["server"]:
                raise ValueError("Local credentials require the configured server")
            return None
        port, version = host["server_port"], host["version"]
        if (
            type(version) is not int
            or version < 1
            or type(port) is not int
            or not 1 <= port <= 65535
            or not isinstance(server, str)
            or len(server) > 253
            or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in server.split(".")
            )
        ):
            raise ValueError("Invalid managed FRP host")
        if re.fullmatch(r"[0-9.]+", server):
            ipaddress.IPv4Address(server)
        return server, port, version

    def change_host(self, endpoint, token):
        if endpoint == self.managed_host:
            return
        # Reload only updates proxies. Switching endpoints or credentials needs a login.
        self.stop()
        if endpoint is not None:
            if (
                not isinstance(token, str)
                or not 1 <= len(token) <= 4096
                or not token.isprintable()
                or token != token.strip()
            ):
                raise ValueError("Invalid FRP credential")
            flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
            fd = os.open(self.managed_file, flags, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
            self.managed_host = endpoint

    def apply(self, spec):
        spec = spec.copy()
        rev = spec.pop("revision")
        token = spec.pop("frps_token", None)
        c = self.c
        if rev != hashlib.sha256(
            json.dumps(spec, sort_keys=True).encode()
        ).hexdigest() or any(c[k] != spec[k] for k in ("router_id", "member_id")):
            raise ValueError("Plan does not match local configuration")
        endpoint = self.endpoint(spec)
        if self.revision == rev and (
            not self.error
            or (
                self.error in CONNECTION_ERRORS
                and self.proc is not None
                and self.proc.poll() is None
            )
        ):
            return
        if not spec["proxies"]:
            self.stop()
        else:
            if self.proc is None or endpoint != self.managed_host:
                server, port = (
                    endpoint[:2] if endpoint else (c["server"], c["server_port"])
                )
                self.verify_tls(server, port)
            self.change_host(endpoint, token)
            config = self.config(spec["proxies"])
            candidate = self.runtime / "candidate.json"
            candidate.write_text(json.dumps(config))
            subprocess.run(
                [self.binary, "verify", "-c", str(candidate)],
                timeout=5,
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            os.replace(candidate, self.path)
            if self.proc is not None:
                try:
                    self.admin("reload?strictConfig=true")
                except OSError:
                    self.stop_process()
            if self.proc is None:
                self.proc = subprocess.Popen([self.binary, "-c", str(self.path)])
                self.started = time.monotonic()
            self.expected = {p["name"] for p in spec["proxies"]}
        self.revision = rev
        self.error = ""
        logging.info("Applied revision %.10s (%s proxies)", rev, len(spec["proxies"]))

    def tick(self):
        try:
            request = urllib.request.Request(
                self.url,
                data=json.dumps(self.report()).encode(),
                headers={
                    "Content-Type": "application/json",
                    "Authorization": "Bearer " + self.token,
                    "X-One-Tunnel": "1",
                },
            )
            with self.http.open(request, timeout=8) as res:
                spec = json.load(res)
        except (ValueError, OSError) as exc:
            logging.warning("Controller unavailable (%s)", type(exc).__name__)
            if (
                getattr(exc, "code", 0) in (401, 403, 404)
                or time.monotonic() - self.last >= LEASE_SECONDS
            ):
                self.stop()
            return
        try:
            self.apply(spec)
            self.last = time.monotonic()
        except ConnectionFailure as exc:
            self.stop()
            self.error = exc.code
            logging.warning("FRP connection preflight failed (%s)", exc.code)
        except Exception as exc:
            self.stop()
            self.error = (
                "policy" if isinstance(exc, (KeyError, ValueError)) else "apply"
            )
            logging.error("Rejected plan (%s)", type(exc).__name__)


def main():
    os.umask(0o077)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    done = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: done.set())
    signal.signal(signal.SIGINT, lambda *_: done.set())
    agent = Agent(tomllib.loads(Path(sys.argv[1]).read_text()))
    try:
        while not done.is_set():
            agent.tick()
            done.wait(5)
    finally:
        agent.stop()


if __name__ == "__main__":
    main()
