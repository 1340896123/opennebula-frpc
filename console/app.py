import hashlib
import json
import os
import secrets
import time
import tomllib
from pathlib import Path
from threading import Lock
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, SecretStr

from . import db, hosts
from .demo import Demo
from .fireedge import COOKIE as FIREEDGE_COOKIE
from .fireedge import FireEdgeSession
from .inventory import Inventory
from .rules import Rule, plan, proxy_name, public, usable, validate

STATIC = Path(__file__).parent / "static"
COOKIE = "one_tunnel_session"

AGENT_ERRORS = {
    "credentials": "FRP 认证配置无法下发，请检查主机信息",
    "tls_hostname": "frps 证书与连接地址不匹配；使用 IP 时，证书必须包含对应 IP SAN",
    "tls_trust": "frps 证书不受信任或 CA 无法读取；请配置正确 CA，并确认证书 SAN 匹配连接地址",
    "tls_expired": "frps 证书已过期或尚未生效，请检查证书有效期和系统时间",
    "tls": "frps TLS 握手失败，请检查服务端 TLS 配置",
    "connect": "无法连接 frps 控制端口，请检查地址、端口、网络及防火墙",
    "registration": "frpc 未完成代理注册，请检查 Token、FRP 版本及服务端端口限制",
}


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=128, pattern=r"^[^:\s]+$")
    token: SecretStr = Field(min_length=1, max_length=4096)


class Switch(BaseModel):
    enabled: bool = Field(strict=True)


class Report(BaseModel):
    member_id: int
    server: str | None = Field(default=None, max_length=253)
    server_port: int | None = Field(default=None, ge=1, le=65535, strict=True)
    version: str = Field(max_length=32, pattern=r"^[0-9a-zA-Z.+-]*$")
    revision: str = Field(default="", max_length=64)
    status: dict[str, Literal["running", "pending", "error"]] = Field(
        default_factory=dict, max_length=5000
    )
    error: Literal[
        "",
        "apply",
        "status",
        "policy",
        "tls",
        "tls_hostname",
        "tls_trust",
        "tls_expired",
        "connect",
        "registration",
    ] = ""


def create_app(config=None):
    cfg = config or tomllib.loads(Path(os.environ["TUNNEL_CONFIG"]).read_text())
    demo = cfg.get("demo") is True
    store = db.Store(cfg["database"], demo)
    source = Demo(store) if demo else Inventory(cfg)
    shared_session = (
        FireEdgeSession(cfg) if not demo and cfg.get("fireedge_session_url") else None
    )
    app = FastAPI(
        title="OpenNebula 虚拟路由器 · 隧道 API",
        version="1.0.0",
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    sessions, mutex = {}, Lock()
    policies = {p["id"]: p for p in source.cfg["routers"]}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if (
            request.method not in ("HEAD", "GET", "OPTIONS")
            and request.headers.get("x-one-tunnel") != "1"
        ):
            return JSONResponse({"detail": "需要 X-One-Tunnel 请求头"}, 403)
        res = await call_next(request)
        res.headers["Cache-Control"] = "no-store"
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'self'; "
            "object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        res.headers["Referrer-Policy"] = "no-referrer"
        return res

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        if request.url.path.endswith("/frp-host"):
            return JSONResponse(
                {"detail": "请填写有效的域名或 IPv4 地址、控制端口和非空 Token"}, 422
            )
        return JSONResponse(
            {"detail": "请求参数不正确，请检查名称、协议和端口范围"}, 422
        )

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC / "index.html")

    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")

    if demo and cfg.get("download"):

        @app.get("/download", include_in_schema=False)
        def download():
            return FileResponse(cfg["download"], filename="one-tunnel-7.4.1.zip")

    def key(req):
        h = req.headers.get("authorization", "")
        return h[7:] if h.startswith("Bearer ") else req.cookies.get(COOKIE, "")

    @app.get("/api/auth")
    def auth_settings():
        return {
            "mode": "sunstone" if shared_session else "independent",
            "login_url": "/fireedge/sunstone",
        }

    def identity(req: Request):
        if demo:
            return 0, "oneadmin", False
        if shared_session:
            return shared_session.identity(req.cookies.get(FIREEDGE_COOKIE))
        with mutex:
            entry = sessions.get(key(req))
            if not entry or entry[0] <= time.time():
                sessions.pop(key(req), None)
                raise HTTPException(401, "请登录 OpenNebula")
        return source.identity(entry[1])

    def allowed(uid, rid):
        return rid in policies and uid in policies[rid]["operators"]

    def router(user, rid, force=True):
        if not allowed(user[0], rid):
            raise HTTPException(403, "未授权访问此虚拟路由器")
        r = source.get(force).get(rid)
        if not r:
            raise HTTPException(404, "未找到已绑定的虚拟路由器或成员实例")
        return r

    @app.post("/api/session")
    def login(data: Login, response: Response, api_token: bool = False):
        if shared_session:
            raise HTTPException(403, "已复用 Sunstone 会话，无需单独登录控制台")
        if demo:
            raise HTTPException(403, "演示环境无需登录")
        auth = data.username + ":" + data.token.get_secret_value()
        uid, name, _ = source.identity(auth)
        token = secrets.token_urlsafe(32)
        with mutex:
            now = time.time()
            for k in [k for k, v in sessions.items() if v[0] <= now]:
                sessions.pop(k)
            if len(sessions) >= 500:
                raise HTTPException(429, "会话过多")
            sessions[token] = (now + 3600, auth)
        if api_token:
            return {"bearer": token, "expires_in": 3600}
        response.set_cookie(
            COOKIE,
            token,
            secure=True,
            httponly=True,
            samesite="strict",
            max_age=3600,
            path=cfg.get("cookie_path", "/one-tunnel/"),
        )
        return {"name": name, "uid": uid}

    @app.delete("/api/session")
    def logout(req: Request, response: Response):
        if shared_session:
            raise HTTPException(
                409, "控制台与 Sunstone 共用会话，请在 Sunstone 退出登录"
            )
        with mutex:
            sessions.pop(key(req), None)
        if not req.headers.get("authorization"):
            response.delete_cookie(COOKIE, path=cfg.get("cookie_path", "/one-tunnel/"))
        return {"ok": True}

    @app.get("/api/state")
    def state(refresh: bool = False, user=Depends(identity)):
        routers = []
        with store.connect() as conn:
            inventory = source.get(refresh)
            conn.execute("BEGIN")
            for rid, r in inventory.items():
                if not allowed(user[0], rid):
                    continue
                rows = db.rules(conn, rid)
                hb = conn.execute("SELECT * FROM agent WHERE rid=?", (rid,)).fetchone()
                rep = json.loads(hb["data"]) if hb else {}
                last = hb["ts"] if hb else 0
                online = demo or (
                    time.time() - last < 25 and rep.get("member_id") == r["member_id"]
                )
                host = hosts.current(conn, rid)
                local_port = (
                    rep.get("server_port")
                    if rep.get("member_id") == r["member_id"]
                    and rep.get("server") == r["server"]
                    else None
                )
                managed = hosts.metadata(host)
                r = hosts.effective(r, host)
                applied = demo or (
                    online
                    and not rep.get("error")
                    and rep.get("revision") == plan(r, rows, managed)["revision"]
                )
                names = {v["vm_id"]: v["name"] for v in r["targets"]}
                for row in rows:
                    row["vm_name"] = names.get(row["vm_id"], row["vm_name"])
                    row["public"] = public(r, row)
                    status, msg = "running", ""
                    if not row["enabled"]:
                        status = "disabled"
                    elif not usable(r, row):
                        status, msg = (
                            "error",
                            "目标网卡、归属或路由策略已变化，已从下发计划移除",
                        )
                    elif demo:
                        if row["id"] == 1 and row["version"] == 1:
                            status, msg = (
                                "error",
                                "公网端口被占用，请更换端口后重试（演示）",
                            )
                    elif not online:
                        status, msg = "error", "路由器代理离线，实际转发状态未知"
                    elif rep.get("error"):
                        status, msg = (
                            "error",
                            AGENT_ERRORS.get(
                                rep["error"],
                                "代理应用配置或读取状态失败，请检查路由器日志",
                            ),
                        )
                    elif not applied:
                        status = "pending"
                    else:
                        status = rep["status"].get(
                            proxy_name(rid, row["id"]), "pending"
                        )
                        if status == "error":
                            msg = "frpc 未成功注册此代理，请检查端口或域名冲突"
                    row.update(status=status, message=msg)
                events = [
                    dict(row)
                    for row in conn.execute(
                        "SELECT * FROM audit WHERE rid=? "
                        "AND (? OR action NOT IN (?,?)) "
                        "ORDER BY id DESC LIMIT 200",
                        (rid, user[2], hosts.UPDATE_ACTION, hosts.RESET_ACTION),
                    )
                ]
                routers.append(
                    dict(
                        **r,
                        agent_error=rep.get("error", ""),
                        agent_message=AGENT_ERRORS.get(rep.get("error"), ""),
                        frp_host=dict(
                            server_port=host["server_port"] or local_port,
                            local_server=policies[rid].get("server", r["server"]),
                            local_port=local_port,
                            version=host["version"],
                            managed=managed is not None,
                            error=rep.get("error") == "credentials",
                            connection_message=AGENT_ERRORS.get(rep.get("error"), ""),
                        )
                        if user[2] or demo
                        else None,
                        rules=rows,
                        events=events,
                        online=online,
                        synced=applied,
                        frpc="0.72.1" if demo else rep.get("version", ""),
                        last_seen=int(time.time()) if demo else last,
                    )
                )
        return dict(
            user=user[1],
            uid=user[0],
            is_admin=user[2],
            demo=demo,
            download=bool(demo and cfg.get("download")),
            routers=routers,
        )

    def change_host(user, rid, version, data):
        if demo or not user[2]:
            raise HTTPException(403, "仅 OpenNebula 管理员可维护 FRP 主机")
        router(user, rid)
        policy = policies[rid]
        with store.connect(True) as conn:
            return hosts.save(conn, cfg, policy, version, user[1], data)

    @app.put("/api/routers/{rid}/frp-host")
    def set_host(
        rid: int, version: int, data: hosts.HostUpdate, user=Depends(identity)
    ):
        return change_host(user, rid, version, data)

    @app.delete("/api/routers/{rid}/frp-host")
    def reset_host(rid: int, version: int, user=Depends(identity)):
        return change_host(user, rid, version, None)

    @app.post("/api/routers/{rid}/tunnels", status_code=201)
    def create(rid: int, data: Rule, user=Depends(identity)):
        r = router(user, rid)
        with store.connect(True) as conn:
            r = hosts.effective(r, hosts.current(conn, rid))
            row = validate(r, data)
            return db.save(conn, r, row, user[1])

    @app.put("/api/routers/{rid}/tunnels/{tid}")
    def update(rid: int, tid: int, version: int, data: Rule, user=Depends(identity)):
        r = router(user, rid)
        with store.connect(True) as conn:
            r = hosts.effective(r, hosts.current(conn, rid))
            row = validate(r, data)
            return db.save(conn, r, row, user[1], db.current(conn, rid, tid, version))

    @app.patch("/api/routers/{rid}/tunnels/{tid}")
    def switch(rid: int, tid: int, version: int, data: Switch, user=Depends(identity)):
        r = router(user, rid)
        with store.connect(True) as conn:
            r = hosts.effective(r, hosts.current(conn, rid))
            old = db.current(conn, rid, tid, version)
            if data.enabled and not usable(r, old):
                raise HTTPException(409, "目标已失效，请重新选择网卡")
            row = {k: v for k, v in old.items() if k not in ("id", "version")}
            row["enabled"] = data.enabled
            return db.save(conn, r, row, user[1], old)

    @app.delete("/api/routers/{rid}/tunnels/{tid}")
    def remove(rid: int, tid: int, version: int, user=Depends(identity)):
        r = router(user, rid)
        with store.connect(True) as conn:
            r = hosts.effective(r, hosts.current(conn, rid))
            old = db.current(conn, rid, tid, version)
            conn.execute("DELETE FROM tunnels WHERE id=?", (tid,))
            db.log(conn, rid, user[1], "删除", old, r)
        return {"deleted": tid}

    @app.post("/api/routers/{rid}/sync")
    def sync(rid: int, data: Report, request: Request):
        header = request.headers.get("authorization", "")
        digest = hashlib.sha256(header[7:].encode()).hexdigest()
        policy = policies.get(rid)
        if (
            demo
            or not policy
            or not header.startswith("Bearer ")
            or not secrets.compare_digest(policy["agent_sha256"], digest)
            or data.member_id != policy["member_id"]
        ):
            raise HTTPException(403, "代理未授权")
        r = source.get().get(rid)
        if not r:
            raise HTTPException(403, "路由器绑定已失效")
        with store.connect(True) as conn:
            report = data.model_dump()
            host = hosts.current(conn, rid)
            managed = hosts.metadata(host)
            r = hosts.effective(r, host)
            spec = plan(r, db.rules(conn, rid), managed)
            if managed:
                try:
                    if data.server_port is None or not data.server:
                        raise ValueError("Agent upgrade required")
                    token = hosts.decrypt(cfg, policy, host)
                except ValueError:
                    # Persist the failed heartbeat. A 403 also stops stale forwarding.
                    report["error"] = "credentials"
                    spec = JSONResponse({"detail": "FRP 认证配置无法下发"}, 403)
                else:
                    if spec["proxies"] and (
                        data.revision != spec["revision"] or data.error
                    ):
                        spec["frps_token"] = token
            conn.execute(
                "INSERT OR REPLACE INTO agent VALUES(?,?,?)",
                (rid, int(time.time()), json.dumps(report)),
            )
            return spec

    return app
