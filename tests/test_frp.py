"""Integration test: run locally with FRP_DIR and TEST_VM_IP (host's own RFC1918 address)."""

import http.server
import ipaddress
import os
import secrets
import socket
import socketserver
import ssl
import subprocess
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

from router.agent import Agent, ConnectionFailure
from tests.test_console import BASE, KEY, RULE, Fixture


class Origin(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"test-vm-response")

    def log_message(self, *args):
        pass


class Echo(socketserver.BaseRequestHandler):
    def handle(self):
        data, sock = self.request
        sock.sendto(data, self.client_address)


@unittest.skipUnless(
    os.getenv("FRP_DIR") and os.getenv("TEST_VM_IP"), "Set FRP_DIR and TEST_VM_IP"
)
class RealFRP(Fixture, unittest.TestCase):
    def test_reject_certificate_without_ip_san(self):
        self.setup()
        loop = "127.0.0.1"
        bins = Path(os.environ["FRP_DIR"]).resolve()
        cert, key = self.dir / "invalid.pem", self.dir / "invalid.key"
        subprocess.run(
            [
                "openssl",
                "req",
                "-newkey",
                "rsa:2048",
                "-x509",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=missing-san.example.com",
                "-out",
                str(cert),
                "-keyout",
                str(key),
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        with socket.socket() as sock:
            sock.bind((loop, 0))
            port = sock.getsockname()[1]
        config = self.dir / "invalid.toml"
        config.write_text(f'''bindAddr = "{loop}"
bindPort = {port}
transport.tls.force = true
transport.tls.certFile = "{cert}"
transport.tls.keyFile = "{key}"
log.level = "warn"
''')
        process = subprocess.Popen([bins / "frps", "-c", config])
        self.addCleanup(process.wait, 5)
        self.addCleanup(process.terminate)
        for _ in range(30):
            try:
                with socket.create_connection((loop, port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        agent_key = self.dir / "agent.key"
        agent_key.write_text(KEY)
        token = self.dir / "frps.token"
        token.write_text("test-only")
        agent = Agent(
            dict(
                router_id=12,
                member_id=2,
                controller="https://127.0.0.1",
                agent_key_file=str(agent_key),
                runtime=str(self.dir / "runtime"),
                binary=str(bins / "frpc"),
                frps_ca=str(cert),
                server=loop,
                server_port=port,
                frps_token_file=str(token),
            )
        )
        self.addCleanup(agent.stop)
        with self.assertRaises(ConnectionFailure) as got:
            agent.verify_tls(loop, port)
        self.assertEqual(got.exception.code, "tls_hostname")
        self.assertIsNone(agent.proc)

    def test_forward(self):
        ip = os.environ["TEST_VM_IP"]
        net = str(ipaddress.ip_network(ip + "/24", strict=False))
        self.setup(ip, net)
        loop = "127.0.0.1"
        bins = Path(os.environ["FRP_DIR"]).resolve()
        ca = self.dir / "cert.pem"
        key = self.dir / "key.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-newkey",
                "rsa:2048",
                "-x509",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=test.example.com",
                "-addext",
                "subjectAltName=IP:127.0.0.1,IP:127.0.0.2,DNS:test.example.com",
                "-out",
                ca,
                "-keyout",
                key,
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        ports = []
        for i in range(8):
            with socket.socket() as s:
                s.bind((loop, 0))
                ports.append(s.getsockname()[1])
        control, frp, http, https, admin, remote, other, udp = ports
        server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                host=loop,
                port=control,
                ssl_keyfile=str(key),
                ssl_certfile=str(ca),
                log_level="error",
            )
        )
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(setattr, server, "should_exit", True)
        secret = self.dir / "frps.secret"
        secret.write_text(secrets.token_hex(32))
        agent_key = self.dir / "agent.key"
        agent_key.write_text(KEY)
        config = self.dir / "frps.toml"
        config.write_text(f"""
bindAddr = "127.0.0.1"
proxyBindAddr = "127.0.0.1"
bindPort = {frp}
vhostHTTPPort = {http}
vhostHTTPSPort = {https}
transport.tls.force = true
transport.tls.certFile = "{ca}"
transport.tls.keyFile = "{key}"
auth.tokenSource.type = "file"
auth.tokenSource.file.path = "{secret}"
log.level = "warn"
""")
        frps = subprocess.Popen([bins / "frps", "-c", config])
        self.addCleanup(frps.wait, 5)
        self.addCleanup(frps.terminate)
        local = []
        for i in range(3):
            srv = (
                socketserver.UDPServer((ip, 0), Echo)
                if i == 2
                else http_server((ip, 0), Origin)
            )
            if i == 1:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(ca, key)
                srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
            local.append(srv.server_address[1])
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.server_close)
            self.addCleanup(srv.shutdown)
        agent = Agent(
            dict(
                router_id=12,
                member_id=2,
                controller=f"https://127.0.0.1:{control}",
                controller_ca=str(ca),
                agent_key_file=str(agent_key),
                runtime=str(self.dir),
                binary=str(bins / "frpc"),
                server=loop,
                server_port=frp,
                admin_port=admin,
                frps_token_file=str(secret),
                frps_ca=str(ca),
                subnets=[net],
                port_min=10000,
                port_max=65535,
                domain_suffix="example.com",
            )
        )
        self.addCleanup(agent.stop)

        def create(proto, port, pub=None):
            body = {
                **RULE,
                "name": proto,
                "protocol": proto,
                "ip": ip,
                "local_port": port,
                "remote_port": pub,
                "domain": "" if pub else "test.example.com",
            }
            res = self.client.post(BASE, json=body)
            self.assertEqual(res.status_code, 201, res.text)
            return body

        tcp = create("tcp", local[0], remote)
        create("http", local[0])
        create("https", local[1])
        create("udp", local[2], udp)

        def sync():
            for _ in range(20):
                # frpc reads http_proxy even for 127.0.0.1 and ignores NO_PROXY.
                self.assertEqual(agent.c["server"], "127.0.0.1")
                with patch.dict(os.environ, {"http_proxy": ""}):
                    agent.tick()
                if all(x["status"] == "running" for x in self.state()["rules"]):
                    return
                time.sleep(0.25)
            self.fail(agent.report())

        sync()
        pid = agent.proc.pid
        with httpx.Client(trust_env=False, timeout=4) as client:
            for p in (remote, http):
                result = client.get(
                    f"http://127.0.0.1:{p}/", headers={"Host": "test.example.com"}
                )
                self.assertEqual(result.text, "test-vm-response")
            with socket.create_connection((loop, https), timeout=4) as s:
                with ssl.create_default_context(cafile=str(ca)).wrap_socket(
                    s, server_hostname="test.example.com"
                ) as tls:
                    tls.sendall(b"GET / HTTP/1.0\r\nHost: test.example.com\r\n\r\n")
                    self.assertIn(b"test-vm-response", tls.makefile("rb").read())
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(4)
                s.sendto(b"udp-test", (loop, udp))
                self.assertEqual(s.recv(128), b"udp-test")
            self.assertEqual(
                self.client.put(
                    BASE + "/1?version=1", json={**tcp, "remote_port": other}
                ).status_code,
                200,
            )
            sync()
            self.assertEqual(agent.proc.pid, pid)
            self.assertEqual(
                client.get(f"http://127.0.0.1:{other}/").text, "test-vm-response"
            )
            with self.assertRaises(OSError):
                socket.create_connection((loop, remote), timeout=1)

            # Switch to a second real frps with a different address, port and token.
            self.gid = 0
            alt = "127.0.0.2"
            with socket.socket() as s:
                s.bind((alt, 0))
                alt_port = s.getsockname()[1]
            alt_secret = self.dir / "other.secret"
            alt_secret.write_text(secrets.token_hex(32))
            other_config = self.dir / "other.toml"
            other_config.write_text(
                config.read_text()
                .replace(loop, alt)
                .replace(f"bindPort = {frp}", f"bindPort = {alt_port}")
                .replace(str(secret), str(alt_secret))
            )
            second = subprocess.Popen([bins / "frps", "-c", other_config])
            self.addCleanup(second.wait, 5)
            self.addCleanup(second.terminate)
            host_path = "/api/routers/12/frp-host?version="
            body = dict(
                server=alt,
                server_port=alt_port,
                member_id=2,
                token=alt_secret.read_text(),
            )
            self.client.put(host_path + "0", json=body).raise_for_status()
            sync()
            self.assertNotEqual(agent.proc.pid, pid)
            self.assertEqual(
                client.get(f"http://{alt}:{other}/").text, "test-vm-response"
            )
            self.assertNotIn(body["token"], agent.path.read_text())
            self.assertEqual(agent.managed_file.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(OSError):
                socket.create_connection((loop, other), timeout=1)
            self.client.delete(host_path + "1").raise_for_status()
            sync()
            self.assertFalse(agent.managed_file.exists())
            self.assertEqual(
                client.get(f"http://{loop}:{other}/").text, "test-vm-response"
            )
        self.ip = "10.0.0.99" if ip != "10.0.0.99" else "10.0.0.98"
        self.client.get("/api/state?refresh=true")
        agent.tick()
        self.assertIsNone(agent.proc)


http_server = http.server.ThreadingHTTPServer
