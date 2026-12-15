"""Validate the browser's existing HttpOnly session with FireEdge itself.

No JWT key, OpenNebula password, client-supplied UID or independent SSO session
is used. Validation is deliberately performed on every authenticated request so
Sunstone logout, expiration and operator changes take effect immediately.
"""

import re
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from .inventory import is_admin

COOKIE = "FireedgeToken"


class FireEdgeSession:
    def __init__(self, cfg):
        self.cfg = cfg
        self.url = cfg["fireedge_session_url"]
        uri = urlsplit(self.url)
        if (
            (
                uri.scheme != "https"
                and not (uri.scheme == "http" and uri.hostname in ("127.0.0.1", "::1"))
            )
            or not uri.hostname
            or uri.username
            or uri.password
            or uri.query
            or uri.fragment
        ):
            raise ValueError(
                "FireEdge session validation requires HTTPS or loopback HTTP"
            )

    def identity(self, cookie):
        if (
            not cookie
            or len(cookie) > 16384
            or not cookie.isascii()
            or re.search(r"[\x00-\x1f\x7f;]", cookie)
        ):
            raise HTTPException(401, "Sunstone 会话不存在或已失效，请在 Sunstone 登录")
        try:
            response = httpx.get(
                self.url,
                headers={"Cookie": f"{COOKIE}={cookie}", "Accept": "application/json"},
                timeout=8,
                trust_env=False,
                follow_redirects=False,
            )
        except httpx.HTTPError:
            raise HTTPException(
                503, "无法验证 Sunstone 会话，请检查 FireEdge 服务"
            ) from None
        if response.status_code in (401, 403):
            raise HTTPException(401, "Sunstone 会话不存在或已失效，请在 Sunstone 登录")
        if response.status_code != 200:
            raise HTTPException(503, "FireEdge 会话验证接口响应异常")
        try:
            data = response.json()
            user = data["data"]["USER"]
            uid_text, name = user["ID"], user["NAME"]
            if (
                data.get("id") != 200
                or isinstance(uid_text, bool)
                or not re.fullmatch(r"[0-9]{1,15}", str(uid_text))
                or not isinstance(name, str)
                or not 1 <= len(name) <= 128
            ):
                raise ValueError
            uid = int(uid_text)
        except (ValueError, TypeError, KeyError):
            raise HTTPException(503, "FireEdge 未返回有效的会话身份") from None
        if str(user.get("ENABLED", "1")) != "1":
            raise HTTPException(401, "Sunstone 账号已停用")
        if not any(uid in policy["operators"] for policy in self.cfg["routers"]):
            raise HTTPException(403, "此账号没有已授权的虚拟路由器")
        groups = user.get("GROUPS")
        ids = groups.get("ID") if isinstance(groups, dict) else None
        return uid, name, is_admin(uid, user.get("GID"), ids)
