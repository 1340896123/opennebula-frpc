from .db import save
from .rules import Rule, validate


class Demo:
    def __init__(self, store):
        self.routers = {}
        self.cfg = {"routers": []}
        with store.connect(True) as db:
            init = not db.execute("SELECT id FROM audit LIMIT 1").fetchone()
            for rid, name, net, names in [
                (
                    12,
                    "vr-prod-01",
                    24,
                    [
                        "web-prod-01",
                        "dev-server",
                        "gitlab-ce",
                        "media-01",
                        "monitor-01",
                        "dns-internal",
                    ],
                ),
                (18, "vr-test-02", 42, ["sandbox-01", "stage-web"]),
            ]:
                targets = [
                    dict(
                        vm_id=rid * 10 + i,
                        nic_id=0,
                        ip=f"10.{net}.0.{11 + i}",
                        network_id=net,
                        uid=0,
                        name=n,
                    )
                    for i, n in enumerate(names)
                ]
                r = dict(
                    id=rid,
                    name=name,
                    member_id=rid + 60,
                    ready=True,
                    version="7.4.1",
                    targets=targets,
                    networks={str(net): f"10.{net}.0.0/24"},
                    server=f"edge-0{1 if rid == 12 else 2}.example.com",
                    port_min=10000,
                    port_max=59999,
                    domain_suffix="example.com",
                )
                self.routers[rid] = r
                self.cfg["routers"].append(dict(id=rid, operators=[0]))
                if not init:
                    continue
                examples = (
                    [
                        ("网站服务", 0, "https", 443, "www"),
                        ("开发机 SSH", 1, "tcp", 22, 22022),
                        ("GitLab", 2, "https", 443, "git"),
                        ("文件服务", 3, "tcp", 9000, 19000),
                        ("监控面板", 4, "http", 3000, "grafana"),
                        ("DNS 服务", 5, "udp", 53, 10053),
                        ("测试站点", 0, "http", 8080, "staging"),
                        ("远程桌面", 1, "tcp", 3389, 13389),
                    ]
                    if rid == 12
                    else [("测试环境", 1, "https", 443, "test")]
                )
                for title, idx, proto, port, addr in reversed(examples):
                    t = targets[idx]
                    rule = Rule(
                        name=title,
                        vm_id=t["vm_id"],
                        nic_id=0,
                        ip=t["ip"],
                        local_port=port,
                        enabled=title != "测试站点",
                        protocol=proto,
                        domain=addr + ".example.com" if isinstance(addr, str) else "",
                        remote_port=addr if isinstance(addr, int) else None,
                    )
                    save(db, r, validate(r, rule), "oneadmin")

    def get(self, force=False):
        return self.routers
