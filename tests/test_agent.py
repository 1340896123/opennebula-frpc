"""Connection diagnostics must fail closed without exposing credentials."""

import hashlib
import json
import ssl
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from router.agent import Agent, ConnectionFailure
from tests.test_console import BASE, HEADERS, KEY, RULE, Fixture


class AgentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "agent.key").write_text(KEY)
        (self.root / "frps.token").write_text("test-only-frp-token")
        cfg = dict(
            controller="https://127.0.0.1",
            router_id=12,
            member_id=2,
            runtime=str(self.root / "runtime"),
            binary="/fake/frpc",
            agent_key_file=str(self.root / "agent.key"),
            frps_token_file=str(self.root / "frps.token"),
            server="127.0.0.1",
            server_port=7000,
        )
        with patch("router.agent.subprocess.check_output", return_value="0.72.1"):
            self.agent = Agent(cfg)

    def connected_process(self, age=20):
        self.agent.proc = Mock()
        self.agent.proc.poll.return_value = None
        self.agent.started = time.monotonic() - age
        self.agent.expected = {"one-12-1"}
        self.agent.admin = Mock(return_value=b'{"tcp": []}')
        self.agent.verify_tls = Mock()

    def test_empty_admin_status_is_not_successful_registration(self):
        self.connected_process()
        result = self.agent.report()
        self.assertEqual(result["error"], "registration")
        self.assertEqual(result["status"], {"one-12-1": "error"})
        self.agent.proc.terminate.assert_not_called()

    def test_registration_startup_grace(self):
        self.connected_process(age=0)
        self.assertEqual(self.agent.report()["status"], {"one-12-1": "pending"})
        self.assertEqual(self.agent.error, "")
        self.agent.verify_tls.assert_not_called()

    def test_error_category_and_recovery(self):
        self.connected_process()
        self.agent.verify_tls.side_effect = ConnectionFailure("tls_hostname")
        self.assertEqual(self.agent.report()["error"], "tls_hostname")
        self.agent.admin.return_value = (
            b'{"tcp":[{"name":"one-12-1","status":"running","err":""}]}'
        )
        result = self.agent.report()
        self.assertEqual(result["error"], "")
        self.assertEqual(result["status"]["one-12-1"], "running")

    def test_managed_endpoint_checked_not_local_default(self):
        self.connected_process()
        self.agent.managed_host = ("edge.example.com", 7100, 2)
        self.agent.report()
        self.agent.verify_tls.assert_called_once_with("edge.example.com", 7100)

    def test_same_plan_does_not_restart_retrying_frpc(self):
        self.connected_process()
        spec = dict(router_id=12, member_id=2, server="127.0.0.1", proxies=[])
        spec["revision"] = hashlib.sha256(
            json.dumps(spec, sort_keys=True).encode()
        ).hexdigest()
        self.agent.revision = spec["revision"]
        self.agent.error = "registration"
        self.agent.apply(spec)
        self.agent.proc.terminate.assert_not_called()
        self.assertEqual(self.agent.error, "registration")

    def test_certificate_failures_are_bounded_codes(self):
        for verify_code, expected in (
            (64, "tls_hostname"),
            (62, "tls_hostname"),
            (10, "tls_expired"),
            (9, "tls_expired"),
            (18, "tls_trust"),
        ):
            exc = ssl.SSLCertVerificationError("sensitive-server-supplied-text")
            exc.verify_code = verify_code
            context = MagicMock()
            context.wrap_socket.side_effect = exc
            with (
                patch("router.agent.ssl.create_default_context", return_value=context),
                patch("router.agent.socket.create_connection"),
            ):
                with self.assertRaises(ConnectionFailure) as got:
                    self.agent.verify_tls("127.0.0.1", 7000)
                self.assertEqual(got.exception.code, expected)
                self.assertNotIn("sensitive", str(got.exception))
            context.wrap_socket.assert_called_once()
            self.assertEqual(
                context.wrap_socket.call_args.kwargs["server_hostname"], "127.0.0.1"
            )

    def test_probe_does_not_send_token_and_uses_validating_context(self):
        context = MagicMock()
        with (
            patch(
                "router.agent.ssl.create_default_context", return_value=context
            ) as create,
            patch("router.agent.socket.create_connection") as connect,
        ):
            self.agent.verify_tls("127.0.0.1", 7000)
            create.assert_called_once_with(cafile=None)
            connect.return_value.__enter__.return_value.sendall.assert_called_once_with(
                b"\x17"
            )
            context.wrap_socket.assert_called_once_with(
                connect.return_value.__enter__.return_value, server_hostname="127.0.0.1"
            )
            self.assertNotIn("test-only-frp-token", repr(connect.mock_calls))

    def test_connection_and_ca_errors(self):
        with patch("router.agent.socket.create_connection", side_effect=TimeoutError):
            with self.assertRaises(ConnectionFailure) as got:
                self.agent.verify_tls("127.0.0.1", 7000)
            self.assertEqual(got.exception.code, "connect")
        with patch("router.agent.ssl.create_default_context", side_effect=OSError):
            with self.assertRaises(ConnectionFailure) as got:
                self.agent.verify_tls("127.0.0.1", 7000)
            self.assertEqual(got.exception.code, "tls_trust")

    def test_tick_reports_preflight_failure_without_raw_exception(self):
        self.agent.http.open = MagicMock()
        self.agent.http.open.return_value.__enter__.return_value.read.return_value = (
            b"{}"
        )
        self.agent.apply = Mock(side_effect=ConnectionFailure("tls_hostname"))
        self.agent.tick()
        self.assertEqual(self.agent.error, "tls_hostname")
        self.assertIsNone(self.agent.proc)
        self.assertEqual(self.agent.revision, "")


class DiagnosticsAPITests(Fixture, unittest.TestCase):
    def setUp(self):
        self.setup()
        self.gid = 0
        self.client.post(BASE, json=RULE).raise_for_status()

    def test_failure_codes_reach_host_and_mapping_without_secrets(self):
        for error, expected in (
            ("tls_hostname", "IP SAN"),
            ("tls_trust", "CA"),
            ("tls_expired", "有效期"),
            ("connect", "控制端口"),
            ("registration", "Token"),
        ):
            r = self.client.post(
                "/api/routers/12/sync",
                json={
                    "member_id": 2,
                    "version": "0.72.1",
                    "error": error,
                },
                headers={**HEADERS, "Authorization": "Bearer " + KEY},
            )
            self.assertEqual(r.status_code, 200)
            state = self.state()
            self.assertFalse(state["synced"])
            self.assertEqual(state["rules"][0]["status"], "error")
            self.assertIn(expected, state["rules"][0]["message"])
            self.assertIn(expected, state["frp_host"]["connection_message"])
            self.assertNotIn(KEY, json.dumps(state))
        r = self.client.post(
            "/api/routers/12/sync",
            json={
                "member_id": 2,
                "version": "0.72.1",
                "error": "untrusted-raw-detail",
            },
            headers={**HEADERS, "Authorization": "Bearer " + KEY},
        )
        self.assertEqual(r.status_code, 422)
