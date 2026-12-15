import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from fastapi.testclient import TestClient

from console.app import create_app
from console.fireedge import FireEdgeSession
from tests.test_console import AUTH, BASE, HEADERS, KEY, RULE, Fixture

# This is only a fixture cookie. No real browser session or credentials are read.
EXISTING_COOKIE = quote(
    json.dumps({"token": "already-issued-fixture-session"}), safe=""
)


class SSOFixture(Fixture):
    def setup_sso(self):
        self.setup()
        self.valid = True
        self.user_id = "7"
        self.enabled = "1"
        self.response_status = 200
        self.malformed = False
        self.requests = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append((self.path, dict(self.headers)))
                status = owner.response_status
                if (
                    not owner.valid
                    or self.headers.get("Cookie") != f"FireedgeToken={EXISTING_COOKIE}"
                ):
                    status = 401
                body = {
                    "id": status,
                    "data": {
                        "USER": {
                            "ID": owner.user_id,
                            "GROUPS": {"ID": getattr(owner, "groups", ["7"])},
                            "NAME": "operator",
                            "ENABLED": owner.enabled,
                        }
                    },
                }
                if owner.malformed:
                    body = {"id": 200, "data": {"uid": 7}}
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.cfg["fireedge_session_url"] = (
            f"http://127.0.0.1:{server.server_port}/fireedge/api/user/info"
        )
        self.app = create_app(self.cfg)
        self.client = TestClient(
            self.app, base_url="https://testserver", headers=HEADERS
        )
        self.client.cookies.set("FireedgeToken", EXISTING_COOKIE)
        self.addCleanup(self.client.close)


class SSOTests(SSOFixture, unittest.TestCase):
    def setUp(self):
        self.setup_sso()

    def test_existing_cookie_reused_without_independent_session(self):
        self.assertEqual(self.client.get("/api/auth").json()["mode"], "sunstone")
        result = self.client.get("/api/state")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["uid"], 7)
        self.assertEqual(result.json()["user"], "operator")
        self.assertNotIn("set-cookie", result.headers)
        self.assertEqual(len(self.requests), 1)
        path, headers = self.requests[0]
        self.assertEqual(path, "/fireedge/api/user/info")
        self.assertEqual(headers["Cookie"], f"FireedgeToken={EXISTING_COOKIE}")
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("one_tunnel_session", self.client.cookies)

    def test_missing_cookie_and_forged_headers_rejected(self):
        self.client.cookies.clear()
        result = self.client.get(
            "/api/state",
            headers={
                "X-Auth-Username": "operator",
                "X-User-Id": "7",
                "Authorization": "Bearer fake",
            },
        )
        self.assertEqual(result.status_code, 401)
        self.assertEqual(self.requests, [])
        self.client.cookies.set("FireedgeToken", "forged")
        self.assertEqual(self.client.get("/api/state").status_code, 401)

    def test_revocation_not_cached_and_no_legacy_fallback(self):
        self.assertEqual(self.client.get("/api/state").status_code, 200)
        self.valid = False
        self.client.cookies.set(
            "one_tunnel_session", "legacy-session-cannot-bypass-sso"
        )
        self.assertEqual(self.client.get("/api/state").status_code, 401)
        self.assertEqual(len(self.requests), 2)

    def test_router_operator_permission_preserved(self):
        self.user_id = "8"
        self.assertEqual(self.client.get("/api/state").status_code, 403)
        self.assertEqual(self.client.post(BASE, json=RULE).status_code, 403)
        self.user_id = "0"
        self.cfg["routers"][0]["operators"] = [0]
        result = self.client.get("/api/state")
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["uid"], 0)

    def test_host_admin_checked_on_every_request(self):
        path = "/api/routers/12/frp-host?version=0"
        host = dict(server="edge.example.com", server_port=7000, member_id=2, token="secret")
        for groups in (["7"], [False], ["10"], {"0": True}):
            self.groups = groups
            self.assertEqual(self.client.put(path, json=host).status_code, 403)
        self.groups = ["7", "0"]
        self.assertTrue(self.client.get("/api/state").json()["is_admin"])
        self.assertEqual(self.client.put(path, json=host).status_code, 200)
        self.groups = ["7"]
        self.assertEqual(self.client.delete(path[:-1] + "1").status_code, 403)
        self.assertIsNone(self.state()["frp_host"])
        self.assertEqual(self.state()["events"], [])
        self.user_id = "0"
        self.assertEqual(self.client.delete(path[:-1] + "1").status_code, 403)
        self.cfg["routers"][0]["operators"] = [0]
        self.assertEqual(self.client.delete(path[:-1] + "1").status_code, 200)

    def test_no_separate_login_or_logout(self):
        self.assertEqual(self.client.post("/api/session", json=AUTH).status_code, 403)
        self.assertEqual(self.client.delete("/api/session").status_code, 409)
        self.assertEqual(self.requests, [])
        self.assertEqual(self.client.get("/api/state").status_code, 200)

    def test_authenticated_rule_write_and_agent_sync(self):
        result = self.client.post(BASE, json=RULE)
        self.assertEqual(result.status_code, 201)
        self.client.cookies.clear()
        result = self.client.post(
            "/api/routers/12/sync",
            json={
                "member_id": 2,
                "version": "0.72.1",
            },
            headers={"Authorization": "Bearer " + KEY},
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(len(result.json()["proxies"]), 1)
        self.assertEqual(
            self.client.post(
                "/api/routers/12/sync",
                json={
                    "member_id": 2,
                    "version": "0.72.1",
                },
                headers={"Authorization": "Bearer bad"},
            ).status_code,
            403,
        )

    def test_fail_closed_on_fireedge_error(self):
        self.response_status = 500
        self.assertEqual(self.client.get("/api/state").status_code, 503)
        self.response_status = 302
        self.assertEqual(self.client.get("/api/state").status_code, 503)
        self.response_status = 200
        self.malformed = True
        self.assertEqual(self.client.get("/api/state").status_code, 503)
        self.malformed = False
        self.user_id = True
        self.assertEqual(self.client.get("/api/state").status_code, 503)
        with patch(
            "console.fireedge.httpx.get", side_effect=httpx.ConnectError("unavailable")
        ):
            self.assertEqual(self.client.get("/api/state").status_code, 503)

    def test_disabled_account_rejected(self):
        self.enabled = "0"
        self.assertEqual(self.client.get("/api/state").status_code, 401)

    def test_verifier_url_and_cookie_validation(self):
        for url in (
            "http://example.com/user/info",
            "https://user:pass@example.com/info",
            "http://127.0.0.1/info?uid=7",
        ):
            with self.assertRaises(ValueError):
                FireEdgeSession({**self.cfg, "fireedge_session_url": url})
        for cookie in (
            "bad\r\nX-UID: 7",
            "bad;other=value",
            "非有效Cookie",
            "x" * 16385,
        ):
            with self.assertRaises(HTTPException) as exc:
                FireEdgeSession(self.cfg).identity(cookie)
            self.assertEqual(exc.exception.status_code, 401)
