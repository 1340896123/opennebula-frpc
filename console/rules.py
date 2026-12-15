"""Source of truth for rule validation, public endpoints and frpc proxy plans."""

import hashlib
import json
import re
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)
    name: str = Field(min_length=1, max_length=48, pattern=r"^[\p{L}\p{N} _.-]+$")
    vm_id: int = Field(ge=0)
    nic_id: int = Field(ge=0)
    ip: str = Field(max_length=15)
    protocol: Literal["tcp", "udp", "http", "https"]
    local_port: int = Field(ge=1, le=65535)
    remote_port: int | None = Field(None, ge=1024, le=65535)
    domain: str = Field("", max_length=253)
    enabled: bool = True


def public(r, rule):
    return rule["domain"] or f"{r['server']}:{rule['remote_port']}"


def validate(r, data):
    rule = data.model_dump()
    vm = next(
        (
            t
            for t in r["targets"]
            if all(t[k] == rule[k] for k in ("vm_id", "nic_id", "ip"))
        ),
        None,
    )
    if not vm or not r["ready"]:
        raise HTTPException(409, "虚拟路由器或目标网卡不可用，请同步资源")
    if rule["protocol"] in ("http", "https"):
        domain = rule["domain"].lower()
        suffix = r["domain_suffix"].lower()
        label = domain.removesuffix("." + suffix)
        if (
            rule["remote_port"]
            or not suffix
            or label == domain
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
        ):
            raise HTTPException(422, "请使用指定域名下的一级子域名，不填写公网端口")
        rule["domain"] = domain
    elif (
        rule["domain"]
        or not r["port_min"] <= (rule["remote_port"] or 0) <= r["port_max"]
    ):
        raise HTTPException(422, "公网端口超出允许范围或协议参数不匹配")
    rule.update(
        vm_name=vm["name"],
        network_id=vm["network_id"],
        uid=vm["uid"],
        server=r["server"],
    )
    return rule


def usable(r, rule):
    try:
        current = validate(r, Rule(**{k: rule[k] for k in Rule.model_fields}))
        return all(current[k] == rule[k] for k in ("uid", "network_id", "server"))
    except (HTTPException, ValueError, KeyError):
        return False


def proxy_name(rid, tid):
    return f"one-{rid}-{tid}"


def plan(r, rows, frp_host=None):
    proxies = []
    for rule in rows:
        if not rule["enabled"] or not usable(r, rule):
            continue
        proxy = dict(
            name=proxy_name(r["id"], rule["id"]),
            type=rule["protocol"],
            localIP=rule["ip"],
            localPort=rule["local_port"],
        )
        if rule["domain"]:
            proxy["customDomains"] = [rule["domain"]]
        else:
            proxy["remotePort"] = rule["remote_port"]
        proxies.append(proxy)
    payload = {
        "proxies": proxies,
        "server": r["server"],
        "router_id": r["id"],
        "member_id": r["member_id"],
    }
    if frp_host:
        # Only the credential version and pinned control port enter the revision.
        payload["frp_host"] = frp_host
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return dict(revision=digest, **payload)
