# 部署与回滚

如果还没有虚拟路由器，或已有 frps 正在为其他客户端服务，先看[首次接入指南](first-router.md)。已有服务端时请跳过下文的 frps 安装和 frps.token 生成步骤。

本例采用一台管理节点、一台 Alpine 虚拟路由器和一台有公网地址的 Linux frps 主机。管理节点与 FireEdge 共用 HTTPS 域名。独立使用控制台时可跳过第 5 节。配置样例中的域名、ID、端口与网段需要按环境替换。

## 1. 确认网络和身份

1. 使用 Sunstone 或 `onevrouter show 12 -x` 确认虚拟路由器 ID、UID、VMS/ID 与 TEMPLATE/NIC/NETWORK_ID。示例路由器为 12，成员 VM 为 72，二者所有者 UID 均为 7。
2. 使用 `onevm show 72 -x` 和目标 VM 信息确认双方有相同虚拟网络 ID、不同的 IP 地址。示例 VNet 为 24，批准网段为 10.24.0.0/24。目标 VM 必须处于 ACTIVE/RUNNING，使用由 OpenNebula 分配且能从路由器访问的私有地址。不要把管理网络列入白名单。
3. 为控制器准备专用 OpenNebula 盘点账号，授予其查看上述路由器、成员实例和业务 VM 所需的最小只读权限。控制器使用 one.system.version、one.vrouterpool.info 和 one.vmpool.infoextended。操作员使用自己的 OpenNebula 用户名和登录令牌，服务端通过 one.user.info 核实 UID。对接采用真实可用的 OpenNebula XML-RPC 会话凭证，不能直接使用 FireEdge JWT。
4. 虚拟路由器须能访问控制器 HTTPS 和 frps 的控制端口。虚拟机安全组仅允许来自路由器的所需应用流量。公网防火墙将 frps 控制端口 7000 限制在路由器出口地址，映射端口和 80/443 仅开放给预期的访问来源。配置 DNS，将 edge.example.com 及需要的应用域名解析到 frps。无需对公网开放控制器内部端口、XML-RPC、SQLite 或 frpc 管理端口。

各节点将所需项目文件放在 /opt/one-tunnel 下。使用独立系统账号 onetunnel，程序和配置文件由 root 拥有，服务进程只有读取权限。Debian 系统创建用户可以使用以下命令。已有账号可跳过创建。

```sh
useradd --system --user-group --no-create-home --shell /usr/sbin/nologin onetunnel
install -d -m 0750 -o root -g onetunnel /etc/one-tunnel
```

每台路由器需要独立代理密钥。另为每个 frps 信任域生成 FRP 令牌。可在安全管理机生成并通过现有保密渠道分发。下列命令在新建的空密钥目录中执行一次。只向控制器提供代理密钥的摘要。

```sh
umask 077
openssl rand -hex 32 > agent.key
openssl rand -hex 32 > frps.token
tr -d '\r\n' < agent.key | sha256sum
```

| 文件 | 安装位置 |
| --- | --- |
| agent.key | 仅该路由器的 /etc/one-tunnel/agent.key |
| frps.token | 路由器和对应公网节点的 /etc/one-tunnel/frps.token |
| inventory.auth | 仅控制器的 /etc/one-tunnel/inventory.auth，单行 username:token |

上述文件使用 root:onetunnel 和 0640。不要将密钥写入 URL、模板属性或可共享镜像。仅通过 HTTPS 控制台的「编辑 FRP 主机」输入 frps Token。使用单独 frps 实例隔离不同的租户信任域。掌握某一 frps 令牌的管理员可直接向该服务注册代理。

## 2. 公网节点

需要 Linux amd64 或 arm64，提供 curl、tar、sha256sum、install、CA 根证书。目录中运行的安装脚本只安装指定程序，使用固定版本和官方 SHA-256。若节点已存在 FRP，请先检查路径和端口，避免覆盖现有服务。

```sh
cd /opt/one-tunnel
sh router/install-frp.sh frps
install -m 0640 -g onetunnel deploy/frps.example.toml /etc/one-tunnel/frps.toml
```

放置 frps.token 及控制端 TLS 证书链 edge-fullchain.pem、私钥 edge-key.pem。证书 SAN 必须包含 agent.toml 中的 server。证书和私钥要对 onetunnel 可读。修改 frps.toml 的 allowPorts、控制端口和 HTTP/HTTPS 监听。没有域名转发需求时可以去掉两个 vhost 端口，同时将控制器和路由器的 domain_suffix 设为 ""。

```sh
/usr/local/bin/frps verify -c /etc/one-tunnel/frps.toml
install -m 0644 deploy/one-tunnel-frps.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now one-tunnel-frps
```

## 3. 管理节点

在项目目录安装 Python 3.11+ 和依赖。静态前端已包含在包中。生产配置必须独立于 demo.toml，禁止设置 demo = true。请为新安装使用空的 live.sqlite3 路径。

```sh
cd /opt/one-tunnel
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
install -m 0640 -g onetunnel deploy/controller.example.toml /etc/one-tunnel/controller.toml
```

编辑 /etc/one-tunnel/controller.toml 并放置 inventory.auth。XML-RPC 同机可用回环 HTTP，跨主机须使用 HTTPS，可设置 xmlrpc_ca 指向私有 CA 文件。默认 cookie_path 与反向代理的 /one-tunnel/ 对应。

| 配置键 | 取值 |
| --- | --- |
| id、member_id、owner | 路由器 ID、部署代理的成员 VM ID、二者的 UID |
| operators | 有权管理本路由器的操作员 UID。需要维护主机时也要列入管理员 UID |
| vm_owners | 可以被选为目标的业务虚拟机 UID 列表 |
| networks | VNet ID 的字符串到批准的 RFC1918 IPv4 CIDR 的映射 |
| server | frps 域名或 IPv4，需与代理及 TLS 证书相符 |
| port_min、port_max | TCP/UDP 允许的公网端口段，与代理一致且落在 frps 的 allowPorts 内 |
| domain_suffix | 批准的域名后缀。如 apps.example.com 允许 web.apps.example.com |
| agent_sha256 | 该路由器 agent.key 去掉换行后的 SHA-256 小写十六进制值 |

每台 VR 添加独立的 [[routers]] 段。每段密钥和路由器 ID 唯一。使用同一 frps 时统一 server 的写法，避免同一服务器被多个别名重复注册。控制器会拒绝相同协议的重复公网入口，停用后仍保留入口。

```sh
install -m 0644 deploy/one-tunnel.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now one-tunnel
curl -fsS http://127.0.0.1:9304/api/openapi.json > /dev/null
```

systemd 将创建 /var/lib/one-tunnel。会话缓存在进程内，使用一个 worker。将 deploy/nginx.conf 中的限流区放入现有 Nginx 的 http 段，将相应 location 合并到现有 FireEdge HTTPS server 段，保留路径结尾斜线。该文件是分段示例，不能直接替换整个 nginx.conf。确认转发 Authorization 和 X-One-Tunnel。不要记录请求体或授权头。使用 `nginx -t` 校验通过后再 reload。通过 https://cloud.example.com/one-tunnel/ 登录。默认使用独立控制台会话；需要复用已有 Sunstone 登录时，按 [Sunstone 会话复用](sunstone-session.md) 设置顶层 `fireedge_session_url`。

## 4. 虚拟路由器节点

官方 Alpine + OpenRC 镜像需要 Python 3.11+ 和系统 CA。将 router 与 deploy 目录放到设备的 /opt/one-tunnel 下。为非持久化路由器制定启动时的受控配置分发方案，重建后核对 member_id。不要把令牌烘入镜像。

```sh
apk add --no-cache python3 ca-certificates curl coreutils
addgroup -S onetunnel
adduser -S -D -H -G onetunnel onetunnel
install -d -m 0750 -o root -g onetunnel /etc/one-tunnel
cd /opt/one-tunnel
sh router/install-frp.sh frpc
install -m 0640 -g onetunnel deploy/agent.example.toml /etc/one-tunnel/agent.toml
```

放置 agent.key 和 frps.token。编辑 agent.toml，让 controller 包含 /one-tunnel 路径，router_id、member_id、server、port_min、port_max、domain_suffix 与控制器一致。subnets 为网络白名单中的网段。私有 CA 分别指定 controller_ca 和 frps_ca，默认验证系统信任链。仅本机的 17400 用于读取状态和热加载，使用运行时随机口令。请勿另外启动指向同一配置的 frpc 服务。

```sh
install -m 0755 deploy/one-tunnel-vr.openrc /etc/init.d/one-tunnel-vr
rc-update add one-tunnel-vr default
rc-service one-tunnel-vr start
```

systemd 路由器可以改用 deploy/one-tunnel-vr.service。先创建 onetunnel 账号并检查 /usr/bin/python3 版本，再执行下列命令。

```sh
install -m 0644 deploy/one-tunnel-vr.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now one-tunnel-vr
```

<a id="frp-hosts"></a>

### 在控制台维护 frps 主机

1. 升级前备份数据库和配置。先替换各路由器的 `router/agent.py` 并重启 `one-tunnel-vr`。在控制器重新安装 `requirements.txt`，更新 `console` 后重启 `one-tunnel`。启动会自动建表。没有设置覆盖时仍用本地配置。老代理无法接收控制台配置，启用前须完成升级。
2. 在对应路由器的 `operators` 中列入管理员 UID，例如 `[0, 7]`。管理员为 UID 0 或属于 oneadmin 组（组 ID 0）的用户，普通路由器操作员、资源所有者均不会因此获得主机编辑权限。两种登录模式使用相同规则。
3. 打开「主机信息列表」→「编辑主机」，填写目标 frps 的域名或 IPv4、控制端口和对应 Token。每个路由器单独配置，其他路由器不受影响。服务端地址必须与证书 SAN 匹配，路由器需信任其 CA。此操作只改变 frpc 的连接目标，不修改 frps、DNS 或防火墙。
4. 保存时，原主机上的映射连同停用记录一起迁移。入口冲突会取消整次操作。活动映射会随 frpc 重连短暂中断。点击映射数量检查注册状态，再验证实际流量。无活动映射时不启动 frpc，同步成功不代表已验证 Token。
5. 如需回退，编辑主机时将配置来源选为「恢复路由器本地配置」。先检查控制器和代理的默认 server 一致，以及代理的 server_port 和 frps_token_file 仍有效。确认恢复同步后再降级软件。

控制器将 Token 用 AES-256-GCM 加密保存到 SQLite。首次保存时默认在数据库路径后加 `.key` 生成独立的 32 字节二进制密钥（0600）。可通过顶层 `frp_key_file` 指定单独的受保护路径，按服务账号权限预置。密钥与数据库分开保管、备份和恢复。绑定的成员或代理密钥更换后须重新填写 Token。禁止记录请求体和同步响应体。代理仅在运行目录写入独立的 0600 令牌文件，停止转发时清理，保留原有本地令牌文件。

## 5. Sunstone 7.4.1 集成

先确认独立页面正常，且 FireEdge 与控制台使用相同的 HTTPS 源。预编译包针对原版 7.4.1，若现有 ResourcesModule 已有定制，请在相应源码中合并 fireedge/7.4.1.patch 后重新构建，避免丢失原有功能。建议先在测试环境接入。

1. 备份 /etc/one/fireedge/sunstone/remotes-config.yaml 及 views/admin/vrouter-tab.yaml。自定义安装根路径时以实际配置为准。
2. 启用 deploy/nginx.conf 中 /one-tunnel-module/ 的静态映射，确保 Web 服务用户可以读取 fireedge/ResourcesModule 且无写权限。JS 响应使用正确的 JavaScript MIME。检查 https://cloud.example.com/one-tunnel-module/remoteEntry.js 返回 200。
3. 仅替换 remotes-config.yaml 的 ResourcesModule 项，保留其他模块。

```yaml
ResourcesModule:
  name: ResourcesModule
  entry: __HOST__/one-tunnel-module/remoteEntry.js
```

4. 在 views/admin/vrouter-tab.yaml 已有的 info-tabs 下增加 tunnels，与 nics、vms 同级。不要再建第二个 info-tabs。

```yaml
info-tabs:
  # 保留现有各项
  tunnels:
    enabled: true
```

5. 在维护窗口重启 opennebula-fireedge 并刷新页面。选择单个虚拟路由器，打开“内网穿透”标签。该页从 data.vrouter.ID 取得上下文，通过 /one-tunnel/?embed=1&router=12 加载。参数只负责选中资源，权限仍由服务端校验。默认独立模式下，嵌入页的会话保存在页面内存，刷新或重新打开后可能需要重新登录。启用 [Sunstone 会话复用](sunstone-session.md) 后，独立页和嵌入页自动使用同源已有会话，无需重新登录；身份仍由 FireEdge 服务端验证。
6. 需要从源码重建时以普通构建用户在项目根目录运行 `sh fireedge/build.sh`。脚本下载并核对官方发布提交、应用补丁并单独构建 ResourcesModule，结果位于 fireedge/rebuilt。构建依赖 Git、Python 3、Node 和 npm，本次验证使用 Node 24。此构建不会替换线上文件。

## 6. 验收、运维与回滚

- 先在 UI 的“虚拟路由器”查看成员、网段和心跳。使用已授权的测试应用首次创建规则，核对公网入口、VM ID、网卡地址和内网端口。等待“运行中”后从获准的外部客户端访问并核对应用响应。再停用一次并检查公网入口关闭。
- 控制器约缓存 5 秒的盘点数据，增改规则前强制刷新。代理每轮结束后等 5 秒，回报上次状态并取得新计划。规则变更不等同于即时生效。代理报告的运行状态仅表示 frpc 注册状态，不能保证业务进程健康。无有效规则时代理保留心跳并停止 frpc。
- 代理离线超过 25 秒时界面提示异常。代理遇到无权限、绑定失效或计划校验失败会停止受管 frpc。控制器持续不可用时，代理在超过 60 秒租期后的下次失败检查停止 frpc。紧急撤销时同时收紧公网防火墙，在实际节点检查监听状态。
- 无法选到目标时检查 VM 状态、两个所有者白名单及三方共享的 NETWORK_ID。授权或 IP 改变时旧规则停止下发，需要重新编辑。时钟、DNS、CA、frps 端口冲突和网络策略是代理注册失败的常见原因。日志在 /var/log/one-tunnel-vr.log 或相应的 journalctl -u 服务日志。请自行设置日志轮转并保护审计数据。
- 密钥轮换或配置变化后重启对应服务。备份 SQLite 时使用 SQLite 在线备份或先停止写入，限制备份文件权限。独立登录模式下，控制器重启后操作员需重新登录；Sunstone 会话复用模式不创建独立控制台会话，重启控制器不会主动注销已有 Sunstone 会话。
- 仅回滚 UI 时恢复两份 FireEdge 配置并重启 FireEdge，然后移除可选模块映射。此操作不会关闭已有隧道。完整下线应先停用规则，确认关闭后再停用路由器代理、专用 frps 和控制器，撤销令牌并恢复反向代理。保留数据库备份。
