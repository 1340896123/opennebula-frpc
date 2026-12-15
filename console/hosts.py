"""Admin-managed frps endpoints and write-only client credentials."""

import json
import os
import re
import secrets
from ipaddress import IPv4Address
from pathlib import Path
from time import time

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator

from . import db


UPDATE_ACTION = "更新 FRP 主机"
RESET_ACTION = "恢复本地主机"


class HostUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    server: str = Field(min_length=1, max_length=253)
    server_port: int = Field(ge=1, le=65535)
    member_id: int = Field(ge=0)
    token: SecretStr = Field(min_length=1, max_length=4096)

    @field_validator("server")
    @classmethod
    def hostname(cls, value):
        host = value.lower()
        if re.fullmatch(r"[0-9.]+", host):
            return str(IPv4Address(host))
        if any(
            not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
            for label in host.split(".")
        ):
            raise ValueError("Invalid hostname")
        return host

    @field_validator("token")
    @classmethod
    def valid_token(cls, value):
        token = value.get_secret_value()
        if token != token.strip() or not token.isprintable():
            raise ValueError("Invalid FRP token")
        return value


def current(conn, rid):
    row = conn.execute("SELECT * FROM frp_hosts WHERE rid=?", (rid,)).fetchone()
    return row or {"version": 0, "server": None, "server_port": None, "secret": None}


def effective(router, host):
    # Never modify shared OpenNebula inventory objects.
    return {**router, "server": host["server"] or router["server"]}


def metadata(host):
    if host["server"] is None:
        return None
    return {"version": host["version"], "server_port": host["server_port"]}


def context(policy, host):
    # A credential is valid only for its original agent, endpoint and version.
    return json.dumps([
        policy["id"], policy["member_id"], policy["agent_sha256"],
        host["server"], host["server_port"], host["version"],
    ]).encode()


def cipher(cfg, create=False):
    path = Path(cfg.get("frp_key_file", str(cfg["database"]) + ".key"))
    if create and not path.exists():
        # Called under BEGIN IMMEDIATE. Never overwrite an existing key.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(path, flags, 0o600), "wb") as f:
            f.write(AESGCM.generate_key(256))
    if os.name == "posix" and path.stat().st_mode & 0o077:
        raise ValueError("Insecure FRP key permissions")
    key = path.read_bytes()
    if len(key) != 32:
        raise ValueError("Invalid FRP key")
    return AESGCM(key)


def decrypt(cfg, policy, host):
    sealed = host["secret"]
    try:
        aad = context(policy, host)
        return cipher(cfg).decrypt(sealed[:12], sealed[12:], aad).decode()
    except (InvalidTag, OSError, ValueError):
        raise ValueError("FRP credentials unavailable") from None


def save(conn, cfg, policy, version, actor, data):
    rid = policy["id"]
    old = current(conn, rid)
    if old["version"] != version:
        raise HTTPException(409, "主机配置已变更，请刷新后重试")
    version += 1
    server = port = sealed = None
    if data is not None:
        if data.member_id != policy["member_id"]:
            raise HTTPException(409, "路由器成员已变化，请刷新后重试")
        server, port = data.server, data.server_port
        host = {"server": server, "server_port": port, "version": version}
        nonce = secrets.token_bytes(12)
        exists = conn.execute(
            "SELECT 1 FROM frp_hosts WHERE secret IS NOT NULL LIMIT 1"
        ).fetchone()
        try:
            aes = cipher(cfg, create=not exists)
            token = data.token.get_secret_value().encode()
            sealed = nonce + aes.encrypt(nonce, token, context(policy, host))
        except (OSError, ValueError):
            raise HTTPException(503, "请检查控制器 FRP 加密密钥及文件权限") from None
    elif old["server"] is None:
        raise HTTPException(409, "已在使用路由器本地配置")

    previous = effective(policy, old)
    target = server or policy["server"]
    db.rebind(conn, previous, target)
    conn.execute(
        "INSERT OR REPLACE INTO frp_hosts(rid,version,server,server_port,secret) "
        "VALUES(?,?,?,?,?)",
        (rid, version, server, port, sealed),
    )
    endpoint = f"{target}:{port}" if port else target
    conn.execute(
        "INSERT INTO audit(rid,ts,actor,action,name,detail) VALUES (?,?,?,?,?,?)",
        (rid, int(time()), actor, UPDATE_ACTION if sealed else RESET_ACTION,
         endpoint, f"原主机 {previous['server']} · 配置版本 {version}"),
    )
    return {"version": version, "managed": server is not None}
