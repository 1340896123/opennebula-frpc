# REST API

生产示例基址为 `https://cloud.example.com/one-tunnel/`。下表中的路径都相对于基址。浏览器中可在右上角打开 API 文档。机器可读定义在 `api/openapi.json`。使用 JSON 请求体，写请求还须发送 `X-One-Tunnel: 1`。服务端不会把 OpenNebula 盘点凭证、代理密钥或 frps 令牌返回给浏览器。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| GET | api/auth | 无需认证，返回认证模式 mode（independent 或 sunstone）及 login_url |
| POST | api/session?api_token=true | 独立登录模式：用 username 和 token 建立一小时会话，返回 bearer 与 expires_in |
| DELETE | api/session | 独立登录模式：注销当前控制台会话 |
| GET | api/state | 返回 user、uid、demo 和已授权的 routers，附带 targets、rules、events 以及代理状态 |
| GET | api/state?refresh=true | 强制从 OpenNebula 刷新资源 |
| PUT | api/routers/{rid}/frp-host?version={version} | 管理员设置 frps 地址、控制端口和客户端 Token |
| DELETE | api/routers/{rid}/frp-host?version={version} | 管理员移除控制台覆盖配置，恢复本地地址、端口和令牌 |
| POST | api/routers/{rid}/tunnels | 新建，成功返回 201、隧道 id 和 version |
| PUT | api/routers/{rid}/tunnels/{tid}?version={version} | 全量编辑 |
| PATCH | api/routers/{rid}/tunnels/{tid}?version={version} | 只修改 enabled |
| DELETE | api/routers/{rid}/tunnels/{tid}?version={version} | 删除规则并释放管理端的公网入口 |
| POST | api/routers/{rid}/sync | 路由器专用。代理通过单独的 Bearer 密钥上报状态并拉取本路由器的代理列表 |

## Sunstone 会话复用

设置顶层 `fireedge_session_url` 后，受保护接口复用同源浏览器现有的 HttpOnly `FireedgeToken` Cookie。控制器每次请求通过固定 FireEdge `user/info` 接口验证身份，再检查路由器操作员权限，不创建独立控制台会话。不要将 FireEdge JWT 直接作为 XML-RPC 凭证或控制台 Bearer 令牌。

此模式下 `POST api/session` 返回 403，`DELETE api/session` 返回 409；登录和退出统一在 Sunstone 操作。原有独立控制台 Cookie 和 Bearer 不能绕过该模式。代理 `api/routers/{rid}/sync` 保持独立密钥认证，不受此设置影响。完整配置和限制见 [Sunstone 会话复用](sunstone-session.md)。

## 从 Python 调用（独立登录模式）

以下示例只读取并展示可用资源。把 base 换成实际 HTTPS 地址，令牌使用对应 OpenNebula 用户的有效登录令牌部分。若凭证为 username:token 格式，分开填写两部分。独立 UI 省略 api_token 查询参数，使用 Secure、HttpOnly、SameSite=Strict Cookie。

```python
from getpass import getpass
import httpx

base = "https://cloud.example.com/one-tunnel/"
with httpx.Client(base_url=base, headers={"X-One-Tunnel": "1"}, timeout=30) as client:
    auth = client.post("api/session?api_token=true", json={
        "username": input("OpenNebula 用户名 "),
        "token": getpass("OpenNebula 登录令牌 ")
    })
    auth.raise_for_status()
    client.headers["Authorization"] = "Bearer " + auth.json()["bearer"]
    resources = client.get("api/state?refresh=true")
    resources.raise_for_status()
    for router in resources.json()["routers"]:
        print(router["id"], router["name"], router["targets"])
    client.delete("api/session").raise_for_status()
```

## FRP 主机

`GET api/state` 返回经服务端验证的 `is_admin`。仅 UID 0 或 oneadmin 组（GID 0）成员且属于该路由器 `operators` 的用户可以编辑对应主机。独立登录和 Sunstone 会话均在每次请求时校验。普通操作员的 `frp_host` 为 null，仍可读取映射的公网地址。演示环境只读。

每台路由器使用一个 frps 主机。管理员从 `routers[].server` 读取有效地址，从 `routers[].frp_host` 读取 `server_port`、`managed`、`version`、`local_server`、`local_port` 和 `error`。未收到匹配的代理报告时，本地端口为 null。首次写入版本为 0，每次变更后版本递增。

PUT 请求体包含当前 `member_id`、`server`（域名或 IPv4，不含协议、端口或路径）、`server_port`（整数 1–65535）和 `token`（1–4096 个可打印字符，首尾无空白）。每次保存都必须提供目标主机的 Token。DELETE 无请求体。成功时只返回 `version` 和 `managed`。缺少管理权限返回 403，版本冲突、成员变化或公网入口重复返回 409，字段无效返回 422。地址变化时，指向原主机的规则及其入口在同一事务内更新，规则版本递增，请重新读取状态。

## 规则内容

以真实返回的 targets 元素填写 vm_id、nic_id 和 ip。客户端不能指定任意目标地址。下面的请求体先保存一条停用的 TCP 规则。

```json
{
  "name": "业务应用",
  "vm_id": 120,
  "nic_id": 0,
  "ip": "10.24.0.11",
  "protocol": "tcp",
  "local_port": 8080,
  "remote_port": 28080,
  "domain": "",
  "enabled": false
}
```

TCP、UDP 使用 remote_port，domain 留空。HTTP、HTTPS 使用批准后缀下的一级域名，例如 `app.apps.example.com`，此时 remote_port 传 null 或省略。端口为整数，enabled 为布尔值，省略 enabled 时默认启用。

假设服务端返回 id 为 9、version 为 1，在确认访问策略后向 `api/routers/12/tunnels/9?version=1` 发送 PATCH，请求体为 `{"enabled":true}`。每次写入后使用返回的新版本号。收到 409 时重新读取资源，核对是否存在名称、入口、版本冲突或失效网卡。401 表示会话无效，403 表示未授权或缺少写请求头，422 表示字段不合规，503 表示 OpenNebula 调用失败。

## 状态与敏感信息

rules 的 status 为 running、pending、disabled 或 error。disabled 表示期望停用，实际下发是否已确认需同时看路由器的 synced 和 online。message 提供简短诊断。events 为该路由器最近 200 次变更。公网端口的可用性以真实 frps 注册结果为准，平台无法提前知道其他独立客户端的占用。

代理上报 member_id、version、revision、status、error 和本地默认 server、server_port。服务端按 VR ID、成员 ID 和专用密钥授权。使用控制台配置时，同步计划包含目标 server 和 frp_host（配置版本和控制端口）。需要应用有活动映射的新计划或重试时，仅向已认证代理的 HTTPS 同步响应附加 frps_token。该字段不参与 revision 摘要，不能记录同步响应体。未覆盖时使用原有本地文件，代理拒绝用本地 Token 连接其他地址。代理的内网网段、公网端口段和域名限制仍然有效。

## 连接故障上报

路由器 error 字段新增白名单值 tls_hostname、tls_trust、tls_expired、tls、connect、registration。api/state 返回 agent_error 与固定的 agent_message，管理员主机元数据附带 connection_message，规则的 status/message 同时反映故障。不接收任意日志正文，代理在线和配置同步不代表业务访问成功。详见 [连接失败诊断](connection-troubleshooting.md)。
