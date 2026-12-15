"""Optional headless regression test against an isolated demo."""

import os
import shutil
import socket
import tempfile
import threading
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

from console.app import create_app


def check():
    with tempfile.TemporaryDirectory(dir=os.getcwd()) as temp, sync_playwright() as p:
        app = create_app({"database": str(Path(temp) / "ui.db"), "demo": True})
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            base = "http://127.0.0.1:%s/" % sock.getsockname()[1]
            server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
            thread = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            thread.start()
            browser = p.chromium.launch(executable_path=shutil.which("chromium"))
            t = browser.new_page()
            t.set_default_timeout(4000)
            errors = []
            t.on("pageerror", lambda e: errors.append(str(e)))
            find = t.locator

            def click(name):
                t.get_by_role("button", name=name, exact=True).first.click()

            t.goto(base)
            expect(find("tbody tr")).to_have_count(8)
            hosts = t.get_by_role("tab", name="主机信息列表")
            mappings = t.get_by_role("tab", name="内网映射列表")
            hosts.click()
            expect(find(".hosts tbody tr")).to_have_count(2)
            for width in [1440, 1024, 820, 650, 390, 360, 320]:
                t.set_viewport_size(dict(width=width, height=900))
                assert t.evaluate("document.body.scrollWidth") <= width, width
                if width <= 650:
                    name = find(".hostName").first.bounding_box()
                    assert name["width"] > width * 0.7, (width, name)
            t.set_viewport_size(dict(width=1440, height=900))
            hosts.press("ArrowRight")
            expect(mappings).to_have_attribute("aria-selected", "true")
            click("新建隧道")
            find("input[name=name]").fill("UI 测试")
            find("select[name=target]").select_option("0")
            find("input[name=local]").fill("8010")
            find("input[name=remote]").fill("22022")
            click("创建隧道")
            expect(find(".formError")).to_contain_text("占用")
            find("#protocol").select_option("https")
            find("input[name=domain]").fill("ui.example.com")
            click("创建隧道")
            expect(find("tbody tr")).to_have_count(9)
            t.get_by_role("switch", name="停用UI 测试").click()
            expect(t.get_by_role("switch", name="启用UI 测试")).to_be_visible()
            click("编辑隧道")
            find("input[name=name]").fill("UI 修改")
            click("保存修改")
            click("UI 修改")
            expect(find("dialog")).to_contain_text("ui.example.com")
            click("关闭")
            find("#search").fill("UI 修改")
            expect(find("tbody tr")).to_have_count(1)
            click("删除隧道")
            click("确认删除")
            expect(find("tbody tr")).to_have_count(0)
            click("清除筛选条件")
            click("筛选")
            find("select[name=proto]").select_option("udp")
            click("应用筛选")
            expect(find("tbody tr")).to_have_count(1)
            click("操作日志")
            expect(find(".logs")).to_contain_text("删除 · UI 修改")
            click("虚拟路由器")
            click("管理 1 条隧道")
            expect(find("tbody tr")).to_have_count(1)
            find("#router").select_option("12")
            expect(find("tbody tr")).to_have_count(8)
            find("#limit").select_option("5")
            click("下一页")
            expect(find("tbody tr")).to_have_count(3)
            click("API 文档")
            expect(find("dialog")).to_contain_text("OpenAPI")
            click("关闭")
            for width in [1440, 1024, 820, 650, 390, 360, 320]:
                t.set_viewport_size(dict(width=width, height=900))
                assert t.evaluate("document.body.scrollWidth") <= width, width
            t.goto(base + "?embed=1&router=18")
            expect(find("tbody tr")).to_have_count(1)
            expect(find("header")).not_to_be_visible()
            hosts.click()
            expect(find(".hosts tbody tr")).to_have_count(1)
            expect(find(".hosts")).to_contain_text("vr-test-02")
            find(".hosts [data-rid]").click()
            expect(mappings).to_have_attribute("aria-selected", "true")
            click("新建隧道")
            expect(find("dialog")).to_be_visible()
            assert not errors, errors
            browser.close()
            server.should_exit = True
            thread.join(timeout=3)
            print("UI checks passed")


if __name__ == "__main__":
    check()
