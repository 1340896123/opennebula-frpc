import os
import shutil
import socket
import threading
import unittest

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import expect, sync_playwright

from tests.test_console import Fixture


class Live(Fixture, unittest.TestCase):
    def test_auth(self):
        self.setup()
        self.gid = 0
        app = FastAPI()
        app.mount("/one-tunnel", self.app)
        app.mount(
            "/one-tunnel-module", StaticFiles(directory="fireedge/ResourcesModule")
        )
        with socket.socket() as sock, sync_playwright() as p:
            sock.bind(("127.0.0.1", 0))
            base = "http://127.0.0.1:%s/one-tunnel/" % sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            b = p.chromium.launch(
                executable_path=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE")
                or shutil.which("chromium")
            )
            t = b.new_page()
            t.set_default_timeout(4000)
            t.on("pageerror", lambda e: print(e))
            for route in ["", "?embed=1&router=12"]:
                t.goto(base + route)
                t.locator("[name=username]").fill("operator")
                t.locator("[name=token]").fill("test")
                t.locator("form button").click()
                expect(t.locator(".selector")).to_contain_text("vr-01")
                t.get_by_role("tab", name="主机信息列表").click()
                expect(t.get_by_role("button", name="编辑主机")).to_be_visible()
                t.get_by_role("tab", name="内网映射列表").click()
                if not route:
                    t.add_script_tag(
                        url=base.replace(
                            "/one-tunnel/", "/one-tunnel-module/remoteEntry.js"
                        )
                    )
                    assert t.evaluate("typeof ResourcesModule.get") == "function"
                    t.locator("[data-do=account]").click()
                t.locator("[data-do=logout]:visible").click()
                expect(t.locator("[name=username]")).to_be_visible()
            b.close()
            server.should_exit = True
            thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
