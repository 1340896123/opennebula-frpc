"""Read only the OpenNebula fields needed to authorize destinations."""

import re
import ssl
from ipaddress import ip_address, ip_network
from pathlib import Path
from threading import Lock
from time import monotonic
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET
from xmlrpc.client import dumps, loads

import httpx
from fastapi import HTTPException

PRIVATE = tuple(map(ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def is_admin(uid, primary, groups):
    # OpenNebula grants administrator privileges to UID 0 and group 0.
    if not isinstance(groups, list):
        groups = [groups]
    return uid == 0 or any(
        type(gid) in (int, str) and str(gid) == "0" for gid in [primary, *groups]
    )


def validate_settings(cfg):
    uri = urlsplit(cfg["endpoint"])
    if uri.scheme != "https" and not (
        uri.scheme == "http" and uri.hostname in ("127.0.0.1", "::1")
    ):
        raise ValueError("Use HTTPS or local XML-RPC")
    seen, keys = set(), set()
    for r in cfg["routers"]:
        key = r["agent_sha256"]
        if not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError(
                "Expected the lower-case SHA-256 digest of the VR agent key"
            )
        for host in (r["server"], r["domain_suffix"] or "unused"):
            if len(host) > 253 or any(
                not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in host.split(".")
            ):
                raise ValueError("Use a lower-case IPv4 address or DNS hostname")
        if any(
            type(v) is not int or v < 0
            for v in (
                r["id"],
                r["member_id"],
                r["owner"],
                *r["operators"],
                *r["vm_owners"],
            )
        ):
            raise ValueError("IDs and UIDs must be non-negative integers")
        if key in keys or r["id"] in seen:
            raise ValueError("Each VR requires a unique ID and unique agent key")
        keys.add(key)
        seen.add(r["id"])
        if not r["operators"] or not r["vm_owners"] or not r["networks"]:
            raise ValueError("Configure operator, VM owner and network allowlists")
        for nid, cidr in r["networks"].items():
            if not nid.isdigit() or not any(
                ip_network(cidr).subnet_of(p) for p in PRIVATE
            ):
                raise ValueError("Use an IPv4 private subnet per VNet ID")
        if not 1024 <= r["port_min"] <= r["port_max"] <= 65535:
            raise ValueError("Invalid public port range")


def extract(vrouters, vms, cfg, version):
    """A VM must share an approved VNet with both the VR and its designated node."""
    members = {int(m.text) for m in vrouters.findall("./VROUTER/VMS/ID")}
    pool = {int(v.findtext("ID")): v for v in vms.findall("VM")}
    result = {}
    for policy in cfg["routers"]:
        rid = policy["id"]
        vr = vrouters.find(f"./VROUTER[ID='{rid}']")
        host = pool.get(policy["member_id"])
        if (
            vr is None
            or host is None
            or int(vr.findtext("UID")) != policy["owner"]
            or int(host.findtext("UID")) != policy["owner"]
            or str(policy["member_id"]) not in [e.text for e in vr.findall("./VMS/ID")]
        ):
            continue
        targets = []
        networks = policy["networks"]

        def attached(node):
            return {n.findtext("NETWORK_ID") for n in node.findall("./TEMPLATE/NIC")}

        allowed = attached(vr) & attached(host) & set(networks)

        def running(vm):
            return vm.findtext("STATE") == "3" and vm.findtext("LCM_STATE") == "3"

        for vid, vm in pool.items():
            if (
                vid in members
                or not running(vm)
                or int(vm.findtext("UID")) not in policy["vm_owners"]
                or vm.find("TEMPLATE/VROUTER_ID") is not None
                or vm.find("USER_TEMPLATE/VROUTER_ID") is not None
            ):
                continue
            for nic in vm.findall("./TEMPLATE/NIC"):
                nid = nic.findtext("NETWORK_ID")
                if (
                    nid not in allowed
                    or not nic.findtext("IP")
                    or not nic.findtext("NIC_ID")
                ):
                    continue
                try:
                    addr = ip_address(nic.findtext("IP"))
                except ValueError:
                    continue
                net = ip_network(networks[nid])
                if addr in net and addr not in (
                    net.network_address,
                    net.broadcast_address,
                ):
                    targets.append(
                        dict(
                            vm_id=vid,
                            name=vm.findtext("NAME"),
                            uid=int(vm.findtext("UID")),
                            ip=str(addr),
                            network_id=int(nid),
                            nic_id=int(nic.findtext("NIC_ID")),
                        )
                    )
        result[rid] = dict(
            id=rid,
            name=vr.findtext("NAME"),
            member_id=policy["member_id"],
            ready=running(host),
            version=version,
            targets=targets,
            networks={n: networks[n] for n in sorted(allowed)},
            **{
                k: policy[k]
                for k in ("server", "port_min", "port_max", "domain_suffix")
            },
        )
    return result


class Inventory:
    def __init__(self, cfg):
        validate_settings(cfg)
        self.cfg = cfg
        self.tls = ssl.create_default_context(cafile=cfg.get("xmlrpc_ca"))
        self.lock = Lock()
        self.stamp = -100
        self.cache = {}

    def rpc(self, session, method, *args):
        try:
            data = dumps((session, *args), methodname="one." + method, encoding="utf-8")
            response = httpx.post(
                self.cfg["endpoint"],
                content=data.encode(),
                timeout=8,
                headers={"Content-Type": "text/xml"},
                trust_env=False,
                verify=self.tls,
            )
            response.raise_for_status()
            result = loads(response.content)[0][0]
            if result[0]:
                return result[1]
            if method == "user.info":
                raise HTTPException(401, "OpenNebula 账号或登录令牌无效")
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(503, "OpenNebula XML-RPC 连接或响应异常") from None
        raise HTTPException(503, "OpenNebula 请求失败，请检查 XML-RPC 服务和权限")

    def identity(self, session):
        user = ET.fromstring(self.rpc(session, "user.info", -1, False))
        if user.findtext("ENABLED", "1") != "1":
            raise HTTPException(401, "OpenNebula 账号已停用")
        uid = int(user.findtext("ID"))
        if not any(uid in r["operators"] for r in self.cfg["routers"]):
            raise HTTPException(403, "此账号没有已授权的虚拟路由器")
        admin = is_admin(
            uid, user.findtext("GID"), [g.text for g in user.findall("GROUPS/ID")]
        )
        return uid, user.findtext("NAME"), admin

    def get(self, force=False):
        with self.lock:
            if force or monotonic() - self.stamp > 5:
                auth = Path(self.cfg["auth_file"]).read_text().strip()
                version = self.rpc(auth, "system.version")
                vr = ET.fromstring(self.rpc(auth, "vrouterpool.info", -2, -1, -1))
                vm = ET.fromstring(
                    self.rpc(auth, "vmpool.infoextended", -2, -1, -1, -1, "")
                )
                self.cache = extract(vr, vm, self.cfg, version)
                self.stamp = monotonic()
            return self.cache
