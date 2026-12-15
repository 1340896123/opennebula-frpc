import hashlib
import os
import tempfile
import threading
import unittest
from pathlib import Path
from xmlrpc.server import SimpleXMLRPCServer

from fastapi.testclient import TestClient

from console.app import create_app

HEADERS = {"X-One-Tunnel": "1"}
KEY = "test-only" * 6
AUTH = {"username": "operator", "token": "test"}
RULE = dict(
    name="网站",
    vm_id=8,
    nic_id=0,
    ip="10.8.0.18",
    local_port=8008,
    protocol="tcp",
    remote_port=28180,
)
BASE = "/api/routers/12/tunnels"


class Fixture:
    def _dispatch(self, method, params):
        session, *args = params
        if method == "one.user.info":
            assert args == [-1, False]
            if session != "operator:test":
                return [False, "denied", 1]
            gid = getattr(self, "gid", 7)
            user = f"<USER><ID>7</ID><GID>{gid}</GID><NAME>operator</NAME></USER>"
            return [True, user, 0]
        assert session == "reader:test"
        if method == "one.system.version":
            return [True, "7.4.1", 0]
        if method == "one.vrouterpool.info":
            assert args == [-2, -1, -1]
            return [
                True,
                """<VROUTER_POOL><VROUTER><ID>12</ID><NAME>vr-01</NAME><UID>7</UID>
            <VMS><ID>2</ID></VMS><TEMPLATE><NIC><NETWORK_ID>9</NETWORK_ID></NIC></TEMPLATE>
            </VROUTER></VROUTER_POOL>""",
                0,
            ]
        assert method == "one.vmpool.infoextended"
        assert args == [-2, -1, -1, -1, ""]
        vms = ""
        for vid, uid, net, ip, state in [
            (2, 7, 9, "10.8.0.1", 3),
            (8, 7, 9, self.ip, 3),
            (9, 8, 9, self.ip, 3),
            (10, 7, 5, self.ip, 3),
            (11, 7, 9, self.ip, 4),
        ]:
            vms += f"""<VM><ID>{vid}</ID><UID>{uid}</UID><NAME>vm-{vid}</NAME>
            <STATE>{state}</STATE><LCM_STATE>3</LCM_STATE><TEMPLATE><NIC><NETWORK_ID>{net}</NETWORK_ID>
            <NIC_ID>0</NIC_ID><IP>{ip}</IP></NIC></TEMPLATE></VM>"""
        return [True, "<VM_POOL>" + vms + "</VM_POOL>", 0]

    def setup(self, ip=RULE["ip"], subnet="10.8.0.0/24"):
        self.ip = ip
        temp = tempfile.TemporaryDirectory(dir=os.getcwd())
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        auth = self.dir / "auth"
        auth.write_text("reader:test")
        server = SimpleXMLRPCServer(("127.0.0.1", 0), logRequests=False)
        server.register_instance(self)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.cfg = dict(
            endpoint=f"http://127.0.0.1:{server.server_address[1]}/RPC2",
            database=str(self.dir / "live.db"),
            auth_file=str(auth),
            cookie_path="/",
            routers=[
                dict(
                    id=12,
                    member_id=2,
                    owner=7,
                    vm_owners=[7],
                    operators=[7],
                    agent_sha256=hashlib.sha256(KEY.encode()).hexdigest(),
                    networks={"9": subnet},
                    server="127.0.0.1",
                    port_min=10000,
                    port_max=65535,
                    domain_suffix="example.com",
                )
            ],
        )
        self.app = create_app(self.cfg)
        self.client = TestClient(
            self.app, base_url="https://testserver", headers=HEADERS
        )
        self.addCleanup(self.client.close)
        self.assertEqual(self.client.post("/api/session", json=AUTH).status_code, 200)

    def state(self):
        return self.client.get("/api/state").json()["routers"][0]


class APITests(Fixture, unittest.TestCase):
    def setUp(self):
        self.setup()

    def test_access(self):
        self.assertEqual(
            self.client.post("/api/session", json={**AUTH, "token": "bad"}).status_code,
            401,
        )
        self.assertEqual(
            self.client.post(BASE.replace("12", "22"), json=RULE).status_code, 403
        )
        self.assertEqual(
            self.client.post(
                BASE, headers={"X-One-Tunnel": "0"}, json=RULE
            ).status_code,
            403,
        )
        self.assertEqual(self.client.delete("/api/session").status_code, 200)
        self.assertEqual(self.client.get("/api/state").status_code, 401)
        token = self.client.post("/api/session?api_token=true", json=AUTH).json()[
            "bearer"
        ]
        self.assertEqual(
            self.client.get(
                "/api/state", headers={"Authorization": "Bearer " + token}
            ).status_code,
            200,
        )

    def test_scope(self):
        self.assertEqual([t["vm_id"] for t in self.state()["targets"]], [8])
        for invalid in [{"vm_id": 9}, {"nic_id": 2}, {"ip": "127.0.0.1"}, {"vm_id": 2}]:
            self.assertEqual(
                self.client.post(BASE, json={**RULE, **invalid}).status_code, 409
            )
        for invalid in [
            {"remote_port": 7000},
            {"domain": "bad.com"},
            {"protocol": "file"},
            {"local_port": 0},
            {"protocol": "https", "remote_port": None, "domain": "a.other.com"},
            {"plugin": {}},
        ]:
            self.assertEqual(
                self.client.post(BASE, json={**RULE, **invalid}).status_code, 422
            )

    def test_lifecycle(self):
        res = self.client.post(BASE, json=RULE)
        self.assertEqual(res.status_code, 201)
        path = BASE + "/" + str(res.json()["id"])
        self.assertEqual(
            self.client.post(BASE, json={**RULE, "name": "other"}).status_code, 409
        )
        self.assertEqual(
            self.client.patch(path + "?version=1", json={"enabled": False}).status_code,
            200,
        )
        self.assertEqual(self.client.delete(path + "?version=1").status_code, 409)
        self.assertEqual(self.state()["rules"][0]["status"], "disabled")
        self.assertEqual(
            self.client.put(
                path + "?version=2", json={**RULE, "name": "站点"}
            ).status_code,
            200,
        )
        self.assertEqual(self.client.delete(path + "?version=3").status_code, 200)
        self.assertEqual(self.state()["rules"], [])
        self.assertEqual(len(self.state()["events"]), 4)

    def test_sync(self):
        self.client.post(BASE, json=RULE)

        def sync(key=KEY, **kw):
            return self.client.post(
                "/api/routers/12/sync",
                json={"member_id": 2, "version": "0.72.1", **kw},
                headers={"Authorization": "Bearer " + key},
            )

        self.assertEqual(sync("bad").status_code, 403)
        self.assertEqual(sync(member_id=7).status_code, 403)
        data = sync().json()
        self.assertEqual(data["proxies"][0]["localIP"], self.ip)
        self.assertEqual(self.state()["rules"][0]["status"], "pending")
        sync(revision=data["revision"], status={"one-12-1": "running"})
        self.assertEqual(self.state()["rules"][0]["status"], "running")
        self.ip = "10.8.0.20"
        self.client.get("/api/state?refresh=true")
        self.assertEqual(sync().json()["proxies"], [])
        self.assertEqual(self.state()["rules"][0]["status"], "error")
