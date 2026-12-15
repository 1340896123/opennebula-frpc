import os
import secrets
import sqlite3
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from console.app import create_app
from tests.test_console import BASE, HEADERS, KEY, RULE, Fixture

HOST = "/api/routers/12/frp-host?version="
SYNC = "/api/routers/12/sync"


class HostTests(Fixture, unittest.TestCase):
    def setUp(self):
        self.setup()
        self.gid = 0
        self.data = dict(
            server="New.Example.com", server_port=7100, member_id=2,
            token=secrets.token_hex(32),
        )

    def sync(self, **values):
        report = dict(member_id=2, version="0.72.1", server="127.0.0.1", server_port=7000)
        return self.client.post(
            SYNC, json={**report, **values}, headers={"Authorization": "Bearer " + KEY}
        )

    def test_admin_required_even_with_router_access(self):
        self.gid = 7
        self.assertIsNone(self.state()["frp_host"])
        headers = {"X-User-Id": "0", "X-Admin": "true"}
        self.assertEqual(self.client.put(HOST + "0", json=self.data, headers=headers).status_code, 403)
        self.assertEqual(self.client.delete(HOST + "0").status_code, 403)
        self.assertEqual(self.client.post(BASE, json=RULE).status_code, 201)
        self.gid = 0
        self.assertEqual(self.client.put(HOST.replace("12", "23") + "0", json=self.data).status_code, 403)
        app = create_app(dict(demo=True, database=str(self.dir / "demo.db")))
        with TestClient(app, headers=HEADERS) as client:
            self.assertEqual(client.put(HOST + "0", json=self.data).status_code, 403)

    def test_validate_endpoint(self):
        for invalid in [
            {"server": "https://new.example.com"}, {"server": "user@host"},
            {"server": "1.2.3.999"}, {"server": "bad..host"},
            {"server_port": 0}, {"server_port": 65536}, {"server_port": True},
            {"token": ""}, {"token": "  "}, {"token": "line\nbreak"},
            {"is_admin": True},
        ]:
            result = self.client.put(HOST + "0", json={**self.data, **invalid})
            self.assertEqual(result.status_code, 422)
            self.assertNotIn(self.data["token"], result.text)
        changed = {**self.data, "member_id": 4}
        self.assertEqual(self.client.put(HOST + "0", json=changed).status_code, 409)

    def test_rebind_rotate_and_restore(self):
        self.client.post(BASE, json=RULE).raise_for_status()
        self.client.post(BASE, json={
            **RULE, "name": "off", "enabled": False, "remote_port": 28181,
        }).raise_for_status()
        original = self.sync().json()
        self.assertNotIn("frp_host", original)
        self.assertEqual(self.state()["frp_host"]["server_port"], 7000)
        result = self.client.put(HOST + "0", json=self.data)
        self.assertEqual(result.json(), {"managed": True, "version": 1})
        self.assertEqual(self.client.put(HOST + "0", json=self.data).status_code, 409)
        state = self.state()
        self.assertFalse(state["synced"])
        self.assertEqual(state["server"], "new.example.com")
        self.assertEqual(state["rules"][0]["public"], "new.example.com:28181")
        self.assertEqual(state["rules"][0]["status"], "disabled")
        self.assertEqual(state["rules"][1]["version"], 2)
        self.assertNotIn(self.data["token"], self.client.get("/api/state").text)
        self.assertNotIn(self.data["token"].encode(), Path(self.cfg["database"]).read_bytes())
        if os.name == "posix":
            self.assertEqual(Path(self.cfg["database"] + ".key").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.sync(server_port=None).status_code, 403)
        self.assertTrue(self.state()["frp_host"]["error"])
        self.assertEqual(self.client.post(SYNC, json={"member_id": 2, "version": "1"}).status_code, 403)
        plan = self.sync().json()
        self.assertEqual(plan["server"], "new.example.com")
        self.assertEqual(plan["frp_host"]["server_port"], 7100)
        self.assertEqual(plan["frps_token"], self.data["token"])
        self.assertEqual(len(plan["proxies"]), 1)
        steady = self.sync(revision=plan["revision"]).json()
        self.assertNotIn("frps_token", steady)
        self.assertTrue(self.state()["synced"])
        self.data["token"] = secrets.token_hex(24)
        self.client.put(HOST + "1", json=self.data).raise_for_status()
        rotated = self.sync(revision=plan["revision"]).json()
        self.assertNotEqual(rotated["revision"], plan["revision"])
        self.assertEqual(rotated["frps_token"], self.data["token"])
        self.assertEqual(self.client.delete(HOST + "1").status_code, 409)
        self.client.delete(HOST + "2").raise_for_status()
        self.assertEqual(self.sync().json(), original)
        self.assertFalse(self.state()["frp_host"]["managed"])
        self.assertEqual(self.state()["rules"][0]["public"], "127.0.0.1:28181")

    def test_reservation_conflict_rolls_back(self):
        self.client.post(BASE, json=RULE).raise_for_status()
        with sqlite3.connect(self.cfg["database"]) as conn:
            conn.execute(
                "INSERT INTO tunnels(rid,name,binding,version,data) "
                "VALUES(99,'occupied','tcp://new.example.com:28180',1,'{}')"
            )
        result = self.client.put(HOST + "0", json=self.data)
        self.assertEqual(result.status_code, 409)
        state = self.state()
        self.assertEqual(state["frp_host"]["version"], 0)
        self.assertEqual(state["rules"][0]["version"], 1)
        self.assertEqual(len(state["events"]), 1)

    def test_endpoint_tampering_fails_closed(self):
        self.client.post(BASE, json=RULE).raise_for_status()
        self.client.put(HOST + "0", json=self.data).raise_for_status()
        with sqlite3.connect(self.cfg["database"]) as conn:
            conn.execute("UPDATE frp_hosts SET server_port=7001")
        response = self.sync()
        self.assertEqual(response.status_code, 403)
        self.assertNotIn(self.data["token"], response.text)
        self.assertTrue(self.state()["frp_host"]["error"])
