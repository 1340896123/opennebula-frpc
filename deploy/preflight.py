#!/usr/bin/env python3
"""Read-only first-router checks for OpenNebula 7.4. Use the normal CLI account."""

import argparse
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from ipaddress import IPv4Address, IPv4Network

PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))


def query(program, *args):
    """Keep raw XML, including user templates and CONTEXT, out of the report."""
    try:
        return subprocess.run(
            [program, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if program == "oned" else subprocess.DEVNULL,
            timeout=45,
            check=True,
        ).stdout
    except FileNotFoundError:
        print(f"[待查] 找不到 {program}，请核对 CLI 和 PATH")
    except subprocess.CalledProcessError as exc:
        print(f"[待查] {program} 返回 {exc.returncode}，请在本机检查权限和连接")
    except (OSError, subprocess.TimeoutExpired):
        print(f"[待查] {program} 无法运行或超时")
    return None


def read_xml(tag, program, *args):
    text = query(program, *args, "-x")
    if text is None:
        return None
    try:
        node = ET.fromstring(text)
        for item in node.iter():
            item.tag = item.tag.rsplit("}", 1)[-1]
        if node.tag == tag:
            return node
    except ET.ParseError:
        pass
    print(f"[待查] {program} 未返回预期的 {tag} XML")
    return None


def num(node, path):
    value = node.findtext(path, "").strip()
    return int(value) if re.fullmatch(r"[0-9]{1,15}", value) else None


def clusters(node):
    return {
        int(e.text)
        for e in node.findall("CLUSTERS/ID")
        if re.fullmatch(r"[0-9]{1,10}", e.text or "")
    }


def ids(items):
    return ",".join(map(str, sorted(items))) or "无"


def ranges(vnet):
    """Evaluate each range independently. A pool size is not a subnet mask."""
    available = 0
    uncertain = False
    for ar in vnet.findall("AR_POOL/AR"):
        arid = num(ar, "AR_ID")
        size, used = num(ar, "SIZE"), num(ar, "USED_LEASES")

        def field(name):
            return (
                ar.findtext(name) or vnet.findtext("TEMPLATE/" + name) or ""
            ).strip()

        try:
            start = IPv4Address(ar.findtext("IP", ""))
        except ValueError:
            print(f"[提示] AR {arid} 无有效的 IPv4 起始地址，略过")
            continue
        if not size or used is None or not 0 <= used <= size:
            print(f"[待查] AR {arid} 地址池大小或使用量未知")
            uncertain = True
            continue
        try:
            end = IPv4Address(int(start) + size - 1)
            mask = field("NETWORK_MASK")
            if not mask:
                mask = field("MASK") or field("NETMASK")
                if mask:
                    print(f"[待查] AR {arid} 仅声明了备用掩码，请核实来宾实际前缀")
                    uncertain = True
            net = IPv4Network(f"{start}/{mask}", strict=False)
        except ValueError:
            print(f"[待查] AR {arid} 掩码缺失或无效，无法推定 CIDR，剩余 {size - used}")
            uncertain = True
            continue
        if end not in net or not any(net.subnet_of(block) for block in PRIVATE):
            print(f"[待查] AR {arid} 跨子网或不是控制器支持的 RFC1918 私网")
            uncertain = True
            continue
        gateway = None
        try:
            gw = IPv4Address(field("GATEWAY"))
            if gw in net and gw not in (net.network_address, net.broadcast_address):
                gateway = gw
        except ValueError:
            pass
        dns = "已配置" if field("DNS") else "未声明"
        print(
            f"AR {arid}  CIDR={net}  地址={start}..{end}  剩余={size - used}/{size}  "
            f"网关={gateway or '缺失或不在子网内'}  DNS={dns}"
        )
        if not gateway:
            print("[待查] 需确认此网卡的默认路由")
            uncertain = True
        if (
            start == net.network_address
            or end == net.broadcast_address
            or (gateway and start <= gateway <= end)
        ):
            print("[待查] 地址池覆盖网关或网络/广播地址，请确认保留地址已排除")
            uncertain = True
        available += size - used
    if not vnet.findall("AR_POOL/AR"):
        print("[待查] 未发现地址池，请检查 VNet 的 AR 配置和查看权限")
        uncertain = True
    return available, uncertain


def inspect(vnet_id):
    version = query("oned", "-v")
    match = re.search(rb"OpenNebula\s+([0-9.]+)", version or b"")
    print("OpenNebula", match[1].decode() if match else "版本待核实")
    vnet = read_xml("VNET", "onevnet", "show", str(vnet_id))
    if vnet is None or num(vnet, "ID") != vnet_id:
        print("[待查] 无法确认指定虚拟网络")
        return 2
    cids = clusters(vnet)
    ready = num(vnet, "STATE") == 1
    print(
        f"VNet ID={vnet_id}  READY={ready}  集群={ids(cids)}  已用租约={num(vnet, 'USED_LEASES')}"
    )
    available, uncertain = ranges(vnet)
    checks = (
        []
        if ready and cids and not uncertain and match and match[1] == b"7.4.1"
        else ["核实网络或版本"]
    )
    hosts = read_xml("HOST_POOL", "onehost", "list")
    dss = read_xml("DATASTORE_POOL", "onedatastore", "list")
    if hosts is None or dss is None:
        checks.append("确认主机和存储")
    else:
        usable = set()
        for cid in sorted(cids):
            online = [
                num(h, "ID")
                for h in hosts.findall("HOST")
                if num(h, "CLUSTER_ID") == cid
                and num(h, "STATE") in (1, 2)
                and num(h, "ID") is not None
            ]
            stores = {
                kind: [
                    num(d, "ID")
                    for d in dss.findall("DATASTORE")
                    if num(d, "TYPE") == kind
                    and num(d, "STATE") == 0
                    and cid in clusters(d)
                    and num(d, "ID") is not None
                ]
                for kind in (0, 1)
            }
            print(
                f"集群 {cid}  在线/监控中主机 ID={ids(online)}  IMAGE DS={ids(stores[0])}  SYSTEM DS={ids(stores[1])}"
            )
            if online and stores[0] and stores[1]:
                usable.add(cid)
        if not usable:
            checks.append("确认同集群计算和存储资源")
    routers = read_xml("VROUTER_POOL", "onevrouter", "list")
    vms = read_xml("VM_POOL", "onevm", "list")
    if routers is None or vms is None:
        checks.append("确认路由器和虚拟机")
    else:
        members = {m.text for m in routers.findall("VROUTER/VMS/ID")}
        active = {
            str(num(v, "ID"))
            for v in vms.findall("VM")
            if num(v, "ID") is not None
            and num(v, "STATE") == 3
            and num(v, "LCM_STATE") == 3
            and any(
                num(n, "NETWORK_ID") == vnet_id and n.findtext("IP")
                for n in v.findall("TEMPLATE/NIC")
            )
        }
        current = [
            r
            for r in routers.findall("VROUTER")
            if any(num(n, "NETWORK_ID") == vnet_id for n in r.findall("TEMPLATE/NIC"))
        ]
        running = False
        for vr in current:
            live = {num_id.text for num_id in vr.findall("VMS/ID")} & active
            running |= bool(live)
            print(
                f"已接入 VR ID={num(vr, 'ID')}  UID={num(vr, 'UID')}  本网络运行中成员 VM ID={ids(live)}"
            )
        print(
            f"本网络可见 VR={len(current)}  运行中非成员 VM 数={len(active - members)}"
        )
        if not running:
            checks.append("核实已有 VR 的成员" if current else "创建单节点 VR 并实例化")
        if not active - members:
            checks.append("准备测试 VM")
        if available < int(not running) + int(not (active - members)):
            checks.append("检查 IPv4 可用租约")
    templates = read_xml("VMTEMPLATE_POOL", "onetemplate", "list")
    if templates is None:
        checks.append("检查模板访问权限")
    else:
        vrts = [
            num(t, "ID")
            for t in templates.findall("VMTEMPLATE")
            if t.findtext("TEMPLATE/VROUTER", "").upper() == "YES"
            and num(t, "ID") is not None
        ]
        print("VROUTER=YES 模板 ID=" + ids(vrts))
        if not vrts:
            market = read_xml("MARKETPLACEAPP_POOL", "onemarketapp", "list")
            if market is not None:
                candidates = [
                    num(a, "ID")
                    for a in market.findall("MARKETPLACEAPP")
                    if num(a, "STATE") == 1
                    and num(a, "ID") is not None
                    and re.search(
                        r"v(?:irtual)?[-_ ]?router", a.findtext("NAME", ""), re.I
                    )
                ]
                print("市场中就绪的 VRouter 候选应用 ID=" + ids(candidates))
            checks.append("检查是否需要导入 VRouter 模板")
    print("本次仅查询元数据。仍须在来宾内验证 DNS、控制器 HTTPS 和 frps 出站连接。")
    if checks:
        print("待办（按资源依赖安排执行）")
        for task in checks:
            print("- " + task)
    else:
        print("请继续核验访问权限和来宾网络。")
    return 1 if checks else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vnet", type=int, required=True, help="OpenNebula VNet ID")
    args = parser.parse_args()
    if args.vnet < 0:
        parser.error("VNet ID must be non-negative")
    sys.exit(inspect(args.vnet))
