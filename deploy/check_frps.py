#!/usr/bin/env python3
"""Inspect an existing local frps TOML file, without printing tokens or making connections."""

import argparse
import sys
import tomllib
from pathlib import Path


def allowed(port, rules):
    if not isinstance(rules, list):
        raise ValueError
    for item in rules:
        if "single" in item and item["single"] == port:
            return True
        if "start" in item and item["start"] <= port <= item["end"]:
            return True
    return not rules


def check(path, port=None):
    try:
        with path.open("rb") as f:
            config = tomllib.load(f)
        if "serverAddr" in config or "proxies" in config or "serverPort" in config:
            print("此文件包含 frpc 客户端字段，请指定正在使用的 frps 服务端配置。")
            return 2
        if not any(
            k in config
            for k in ("bindPort", "auth", "bindAddr", "transport", "allowPorts")
        ):
            print("未识别出 frps TOML，请检查配置路径与版本。")
            return 2
        auth = config.get("auth", {})
        tls = config.get("transport", {}).get("tls", {})
        token = auth.get("token", "").strip()
        source = auth.get("tokenSource", {})
        bind = config.get("bindPort", 7000)
        if not isinstance(bind, int) or not 1 <= bind <= 65535:
            raise ValueError
        print(f"frps 控制端口 {bind}")
        issues = []
        if "{{" in str(config) or config.get("includes"):
            issues.append("存在模板或引用，需按部署环境核对最终生效值")
        if auth.get("method", "token") != "token":
            issues.append("非 token 认证，当前代理不直接支持")
        elif source and token:
            issues.append("同时配置了 token 和 tokenSource，请核查")
        elif source.get("type") == "file" and source.get("file", {}).get("path"):
            print("认证使用令牌文件，未打开该文件，需在本机确认内容非空")
        elif token and "{{" not in token:
            print("配置中有非空 token，未显示内容")
        else:
            issues.append("没有确认非空 token，接入前请确认鉴权")
        if not tls.get("certFile") or not tls.get("keyFile"):
            issues.append("未见完整 TLS 证书与私钥配置，不能假定代理可验证默认证书")
        else:
            print("已声明 TLS 证书和私钥，仍须验证有效期、信任链及 SAN")
        if tls.get("trustedCaFile"):
            issues.append("服务端可能要求双向 TLS，当前代理没有提供客户端证书")
        rules = config.get("allowPorts", [])
        if not rules:
            print("未见 allowPorts 限制，建议通过服务端策略和防火墙限制范围")
        if port is not None:
            reserved = [
                bind,
                config.get("vhostHTTPPort"),
                config.get("vhostHTTPSPort"),
                config.get("tcpmuxHTTPConnectPort"),
            ]
            if port in reserved or not allowed(port, rules):
                issues.append("候选端口与服务端监听冲突，或被 allowPorts 排除")
            else:
                print("候选端口通过静态范围检查，仍需确认未占用且已获分配")
        for issue in issues:
            print("[待查] " + issue)
        print("只检查配置声明。未打开密钥文件、未检查进程、未连接网络或修改服务。")
        return int(bool(issues))
    except (ValueError, TypeError, KeyError, AttributeError, OSError):
        print("无法解析当前文件，请在本机确认读取权限和 frps TOML 格式。")
        return 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Path to the active frps TOML")
    parser.add_argument("--port", type=int, help="Optional proposed TCP remote port")
    args = parser.parse_args()
    if args.port is not None and not 1024 <= args.port <= 65535:
        parser.error("Expected a port in the range 1024..65535")
    sys.exit(check(args.config, args.port))
