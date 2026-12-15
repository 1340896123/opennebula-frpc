"""Browser regression with an existing fixture HttpOnly session; no login requests.

Uses a simulated FireEdge validator and simulated OpenNebula inventory. This
never reads real credentials, creates a real login, or logs out a real user.
"""

import os
import socket
import threading
import time
import unittest
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from playwright.sync_api import expect, sync_playwright

from tests.test_console import KEY
from tests.test_sso import EXISTING_COOKIE, SSOFixture


class SharedSessionBrowser(SSOFixture, unittest.TestCase):
    def test_existing_http_only_session(self):
        self.setup_sso()
        app = FastAPI()
        app.mount("/one-tunnel", self.app)

        @app.get("/fireedge/sunstone")
        def existing_parent():
            return HTMLResponse(
                '<iframe title="内网穿透" src="/one-tunnel/?embed=1&router=12" style="width:100%;height:900px"></iframe>'
            )

        with socket.socket() as sock, sync_playwright() as p:
            sock.bind(("127.0.0.1", 0))
            origin = "http://127.0.0.1:%s" % sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            self.addCleanup(lambda: setattr(server, "should_exit", True))
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    self.fail("Test HTTP server failed to start")
                time.sleep(0.02)
            browser = p.chromium.launch(
                headless=True,
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"),
            )
            artifact_dir = os.environ.get("SSO_UI_ARTIFACT_DIR")
            if artifact_dir:
                Path(artifact_dir).mkdir(parents=True, exist_ok=True)

            def screenshot(name):
                if artifact_dir:
                    page.screenshot(path=str(Path(artifact_dir) / name), full_page=True)

            ctx = browser.new_context(viewport={"width": 1440, "height": 1000})
            ctx.add_cookies(
                [
                    {
                        "name": "FireedgeToken",
                        "value": EXISTING_COOKIE,
                        "url": origin,
                        "httpOnly": True,
                        "sameSite": "Lax",
                    }
                ]
            )
            page = ctx.new_page()
            errors, login_posts = [], []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.on(
                "request",
                lambda r: (
                    login_posts.append(r.url)
                    if r.method == "POST"
                    and ("/api/session" in r.url or "/api/auth" in r.url)
                    else None
                ),
            )

            page.goto(origin + "/one-tunnel/")
            expect(page.locator(".selector")).to_contain_text("vr-01")
            self.assertEqual(
                page.locator('input[name="username"],input[name="token"]').count(), 0
            )
            self.assertNotIn("FireedgeToken", page.evaluate("document.cookie"))
            page.reload()
            expect(page.locator(".selector")).to_contain_text("vr-01")
            page.locator('[data-do="account"]').click()
            expect(page.get_by_text("复用 Sunstone 会话", exact=True)).to_be_visible()
            screenshot("sso-standalone-fixture.png")
            host_tab = page.get_by_role("tab", name="主机信息列表")
            expect(host_tab).to_have_count(0)
            for width in (320, 360, 390, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                self.assertLessEqual(page.evaluate("document.body.scrollWidth"), width)
            self.groups = ["7", "0"]
            self.client.post(
                "/api/routers/12/sync",
                json={
                    "member_id": 2,
                    "version": "0.72.1",
                    "error": "tls_hostname",
                },
                headers={"Authorization": "Bearer " + KEY},
            ).raise_for_status()
            page.reload()
            host_tab.click()
            expect(page.locator(".hosts")).to_contain_text("IP SAN")
            for width in (320, 390, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                self.assertLessEqual(page.evaluate("document.body.scrollWidth"), width)
            screenshot("certificate-error.png")
            self.client.post(
                "/api/routers/12/sync",
                json={
                    "member_id": 2,
                    "version": "0.72.1",
                    "error": "",
                },
                headers={"Authorization": "Bearer " + KEY},
            ).raise_for_status()
            page.get_by_role("button", name="编辑主机").click()
            page.locator("[name=server]").fill("edge.example.com")
            page.locator("[name=server_port]").fill("7400")
            screenshot("admin-host-form.png")
            for width in (320, 390, 820, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                self.assertTrue(
                    page.locator("dialog").evaluate(
                        "el => el.scrollWidth <= el.clientWidth"
                    )
                )
            page.locator("[name=frps_token]").fill("ui-test-secret")
            page.get_by_role("button", name="保存主机").click()
            expect(page.locator(".hosts")).to_contain_text("edge.example.com")
            expect(page.locator(".hosts")).to_contain_text("7400")
            expect(page.locator(".hosts")).to_contain_text("控制台管理")
            screenshot("admin-hosts.png")
            page.get_by_role("button", name="编辑主机").click()
            expect(page.locator("[name=frps_token]")).to_have_value("")
            page.locator("#authMode").select_option("local")
            page.get_by_role("button", name="保存主机").click()
            expect(page.locator(".hosts")).to_contain_text("路由器本地")
            self.groups = ["7"]

            page.goto(origin + "/fireedge/sunstone")
            frame = page.frame_locator('iframe[title="内网穿透"]')
            expect(frame.locator(".selector")).to_contain_text("vr-01")
            expect(frame.get_by_text("· Sunstone 会话", exact=True)).to_be_visible()
            self.assertEqual(
                frame.locator('input[name="username"],input[name="token"]').count(), 0
            )
            page.reload()
            expect(frame.locator(".selector")).to_contain_text("vr-01")
            screenshot("sso-embedded-fixture.png")

            self.valid = (
                False  # Simulate logout/expiration at FireEdge, retaining the cookie.
            )
            frame.get_by_role("button", name="同步资源", exact=True).click()
            expect(
                frame.get_by_role("heading", name="Sunstone 会话已失效")
            ).to_be_visible()
            self.assertEqual(
                frame.locator('input[name="username"],input[name="token"]').count(), 0
            )
            self.assertEqual(login_posts, [])
            self.assertEqual(errors, [])
            self.assertTrue(
                all(
                    h["Cookie"] == f"FireedgeToken={EXISTING_COOKIE}"
                    for _, h in self.requests
                )
            )
            print(
                "PASS: existing HttpOnly cookie -> standalone + reload + iframe + reload; no login POST; revoked cookie rejected"
            )
            browser.close()
            server.should_exit = True
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
