import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from deploy import check_frps, preflight

NET = """<VNET><ID>0</ID><CLUSTERS><ID>0</ID></CLUSTERS><STATE>1</STATE>
<USED_LEASES>0</USED_LEASES><TEMPLATE><NETWORK_MASK>255.255.255.0</NETWORK_MASK>
<GATEWAY>10.77.8.1</GATEWAY><DNS>10.77.8.1</DNS><TOKEN>must-not-print</TOKEN>
</TEMPLATE><AR_POOL><AR><AR_ID>0</AR_ID><IP>10.77.8.10</IP>
<SIZE>8</SIZE><USED_LEASES>0</USED_LEASES></AR></AR_POOL></VNET>"""
VM = """<VM><ID>{}</ID><STATE>3</STATE><LCM_STATE>3</LCM_STATE><TEMPLATE>
<NIC><NETWORK_ID>0</NETWORK_ID><IP>10.77.8.{}</IP></NIC></TEMPLATE></VM>"""
POOL = {
    "oned": "OpenNebula 7.4.1",
    "onevnet": NET,
    "onehost": "<HOST_POOL><HOST><ID>0</ID><CLUSTER_ID>0</CLUSTER_ID><STATE>2</STATE></HOST></HOST_POOL>",
    "onedatastore": "<DATASTORE_POOL>"
    + "".join(
        f"<DATASTORE><ID>{k}</ID><TYPE>{k}</TYPE><STATE>0</STATE><CLUSTERS><ID>0</ID></CLUSTERS></DATASTORE>"
        for k in [0, 1]
    )
    + "</DATASTORE_POOL>",
    "onevrouter": "<VROUTER_POOL/>",
    "onevm": "<VM_POOL/>",
    "onetemplate": "<VMTEMPLATE_POOL/>",
    "onemarketapp": "<MARKETPLACEAPP_POOL><MARKETPLACEAPP><ID>51</ID><STATE>1</STATE><NAME>VRouter</NAME></MARKETPLACEAPP></MARKETPLACEAPP_POOL>",
}


class InventoryTests(unittest.TestCase):
    def run_checks(self, **changes):
        pool = {**POOL, **changes}

        def cli(name, *args):
            if name == "oned":
                self.assertEqual(args, ("-v",))
            elif name == "onevnet":
                self.assertEqual(args, ("show", "0", "-x"))
            else:
                self.assertEqual(args, ("list", "-x"))
            return pool[name].encode()

        out = io.StringIO()
        with patch.object(preflight, "query", side_effect=cli), redirect_stdout(out):
            rc = preflight.inspect(0)
        self.assertNotIn("must-not-print", out.getvalue())
        return rc, out.getvalue()

    def test_empty_is_not_no_network(self):
        rc, text = self.run_checks()
        self.assertEqual(rc, 1)
        for value in [
            "10.77.8.0/24",
            "剩余=8/8",
            "IMAGE DS=0",
            "SYSTEM DS=1",
            "候选应用 ID=51",
            "准备测试 VM",
        ]:
            self.assertIn(value, text)

    def test_no_mask_no_guess(self):
        rc, text = self.run_checks(onevnet=NET.replace("255.255.255.0", ""))
        self.assertEqual(rc, 1)
        self.assertIn("无法推定 CIDR", text)

    def test_not_enough_addresses(self):
        _, text = self.run_checks(onevnet=NET.replace("<SIZE>8", "<SIZE>1"))
        self.assertIn("检查 IPv4 可用租约", text)

    def test_live_router_and_vm(self):
        rc, text = self.run_checks(
            onevrouter="""<VROUTER_POOL><VROUTER><ID>0</ID><UID>0</UID><VMS><ID>4</ID></VMS>
          <TEMPLATE><NIC><NETWORK_ID>0</NETWORK_ID></NIC></TEMPLATE></VROUTER></VROUTER_POOL>""",
            onevm="<VM_POOL>" + VM.format(4, 10) + VM.format(5, 11) + "</VM_POOL>",
            onetemplate="<VMTEMPLATE_POOL><VMTEMPLATE><ID>0</ID><TEMPLATE><VROUTER>YES</VROUTER></TEMPLATE></VMTEMPLATE></VMTEMPLATE_POOL>",
            onemarketapp=None,
        )
        self.assertEqual(rc, 0)
        self.assertIn("成员 VM ID=4", text)
        self.assertIn("运行中非成员 VM 数=1", text)
        self.assertIn("VROUTER=YES 模板 ID=0", text)

    def test_wrong_network(self):
        rc, _ = self.run_checks(onevnet=NET.replace("<ID>0", "<ID>5"))
        self.assertEqual(rc, 2)


class EdgeTests(unittest.TestCase):
    def check(self, config, port=28001):
        out = io.StringIO()
        with tempfile.TemporaryDirectory(dir=".") as folder, redirect_stdout(out):
            path = Path(folder) / "frps.toml"
            path.write_text(config)
            rc = check_frps.check(path, port)
            self.assertEqual(path.read_text(), config)
        self.assertNotIn("must-not-print", out.getvalue())
        return rc, out.getvalue()

    def test_no_tls_or_auth(self):
        rc, text = self.check('auth.token = ""')
        self.assertEqual(rc, 1)
        self.assertIn("非空 token", text)
        self.assertIn("TLS", text)

    def test_client_or_malformed(self):
        self.assertEqual(
            self.check('serverAddr="example.invalid"\nauth.token="must-not-print"')[0],
            2,
        )
        self.assertEqual(self.check('auth.token="must-not-print')[0], 2)

    def test_ports_and_conflicts(self):
        config = """bindPort=21000
auth.token="must-not-print"
transport.tls.certFile="tls.crt"
transport.tls.keyFile="tls.key"
allowPorts=[{single=21000},{start=28000,end=28001}]
"""
        self.assertEqual(self.check(config)[0], 0)
        self.assertEqual(self.check(config, 28002)[0], 1)
        self.assertEqual(self.check(config, 21000)[0], 1)
