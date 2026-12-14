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
        self.revision = ""
        self.error = ""
        self.last = 0

    def config(self, proxies):
        c = self.c
        tls = {"enable": True, "serverName": c["server"]}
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
            serverAddr=c["server"],
            serverPort=c["server_port"],
            loginFailExit=False,
            auth={
                "method": "token",
                "tokenSource": {"type": "file", "file": {"path": c["frps_token_file"]}},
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
        self.revision = ""
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(4)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait()
            self.proc = None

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
                                else (
                                    "running" if p["status"] == "running" else "pending"
                                )
                            )
                    self.error = ""
                except (ValueError, KeyError, OSError):
                    self.error = "status"
        return dict(
            version=VERSION,
            revision=self.revision,
            member_id=self.c["member_id"],
            status=status,
            error=self.error,
        )

    def apply(self, spec):
        rev = spec.pop("revision")
        c = self.c
        if rev != hashlib.sha256(
            json.dumps(spec, sort_keys=True).encode()
        ).hexdigest() or any(
            c[k] != spec[k] for k in ("router_id", "member_id", "server")
        ):
            raise ValueError("Plan does not match local configuration")
        if self.revision == rev and not self.error:
            return
        if not spec["proxies"]:
            self.stop()
        else:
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
                    self.stop()
            if self.proc is None:
                self.proc = subprocess.Popen([self.binary, "-c", str(self.path)])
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
