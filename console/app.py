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

from . import db
from .demo import Demo
from .fireedge import COOKIE as FIREEDGE_COOKIE
from .fireedge import FireEdgeSession
from .inventory import Inventory
from .rules import Rule, plan, proxy_name, public, usable, validate

STATIC = Path(__file__).parent / "static"
COOKIE = "one_tunnel_session"


class Login(BaseModel):
    username: str = Field(min_length=1, max_length=128, pattern=r"^[^:\s]+$")
    token: SecretStr = Field(min_length=1, max_length=4096)


class Switch(BaseModel):
    enabled: bool = Field(strict=True)


class Report(BaseModel):
    member_id: int
    version: str = Field(max_length=32, pattern=r"^[0-9a-zA-Z.+-]*$")
    revision: str = Field(default="", max_length=64)
    status: dict[str, Literal["running", "pending", "error"]] = Field(
        default_factory=dict, max_length=5000
    )
    error: Literal["", "apply", "status", "policy"] = ""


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
            return 0, "oneadmin"
        if shared_session:
            return shared_session.identity(req.cookies.get(FIREEDGE_COOKIE))
        with mutex:
            entry = sessions.get(key(req))
            if not entry or entry[0] <= time.time():
                sessions.pop(key(req), None)
                raise HTTPException(401, "请登录 OpenNebula")
        return source.identity(entry[1])

    def allowed(uid, rid):
        return any(
            p["id"] == rid and uid in p["operators"] for p in source.cfg["routers"]
        )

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
        uid, name = source.identity(auth)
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
            raise HTTPException(409, "控制台与 Sunstone 共用会话，请在 Sunstone 退出登录")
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
                applied = demo or (
                    online
                    and not rep.get("error")
                    and rep.get("revision") == plan(r, rows)["revision"]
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
                    elif rep["error"]:
                        status, msg = (
                            "error",
                            "代理应用配置或读取状态失败，请检查路由器日志",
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
                        "SELECT * FROM audit WHERE rid=? ORDER BY id DESC LIMIT 200",
                        (rid,),
                    )
                ]
                routers.append(
                    dict(
                        **r,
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
            demo=demo,
            download=bool(demo and cfg.get("download")),
            routers=routers,
        )

    @app.post("/api/routers/{rid}/tunnels", status_code=201)
    def create(rid: int, data: Rule, user=Depends(identity)):
        r = router(user, rid)
        row = validate(r, data)
        with store.connect(True) as conn:
            return db.save(conn, r, row, user[1])

    @app.put("/api/routers/{rid}/tunnels/{tid}")
    def update(rid: int, tid: int, version: int, data: Rule, user=Depends(identity)):
        r = router(user, rid)
        row = validate(r, data)
        with store.connect(True) as conn:
            return db.save(conn, r, row, user[1], db.current(conn, rid, tid, version))

    @app.patch("/api/routers/{rid}/tunnels/{tid}")
    def switch(rid: int, tid: int, version: int, data: Switch, user=Depends(identity)):
        r = router(user, rid)
        with store.connect(True) as conn:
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
            old = db.current(conn, rid, tid, version)
            conn.execute("DELETE FROM tunnels WHERE id=?", (tid,))
            db.log(conn, rid, user[1], "删除", old, r)
        return {"deleted": tid}

    @app.post("/api/routers/{rid}/sync")
    def sync(rid: int, data: Report, request: Request):
        header = request.headers.get("authorization", "")
        digest = hashlib.sha256(header[7:].encode()).hexdigest()
        policy = next((x for x in source.cfg["routers"] if x["id"] == rid), None)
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
            conn.execute(
                "INSERT OR REPLACE INTO agent VALUES(?,?,?)",
                (rid, int(time.time()), data.model_dump_json()),
            )
            return plan(r, db.rules(conn, rid))

    return app
