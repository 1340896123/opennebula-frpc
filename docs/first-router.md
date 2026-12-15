# 首次接入已有 frps

适用于 OpenNebula 7.4.1。目标是在已有私有网络上运行一台专用虚拟路由器成员，让 frpc 主动连接已有 frps，先验证一项测试服务。业务虚拟机继续使用原来的网关。

**第 1、2 节只读。第 3 节起会分配资源或改变运行状态，请逐项核对后执行。** 不要把完整 XML、frps 配置、令牌或私钥贴到公开问题中。两台主机分别使用本仓库的脚本，不需要把实际服务器配置复制到仓库中。

## 1. 在 OpenNebula Frontend 上检查资源

在能执行 OpenNebula CLI 的账号下运行，通常使用 `sudo -iu oneadmin`。把下列示例网络 ID 改成目标网络的 ID。命令在项目根目录执行。

```bash
oned -v
onevnet list
VNET_ID=24
python3 deploy/preflight.py --vnet "$VNET_ID"
```

脚本只执行版本查询、资源的 list 和网络的 show。它使用现有 CLI 身份，不安装依赖，不改动网络或虚拟机。原始 XML 仅在本机内存中解析。报告包含内部 ID、私网地址范围和网关，分享前仍需检查。

- 退出码 0 表示基本资源可见，1 表示有待办，2 表示目标网络无法确认或参数有误。首次没有路由器时出现 1 属正常现象。
- VNet 为 READY 只能说明对象就绪。已用租约 0 不代表有可用地址。一个非浮动 IP 的路由器成员和一台新测试 VM 通常需要两个可分配的私有 IPv4 地址。确认地址池排除了宿主机、网关、广播地址及其他设备。
- 按 VNet 的集群确认在线计算节点、可用 IMAGE 和 SYSTEM 数据存储及剩余容量。桥接和上游 NAT 需要在实际运行 VM 的计算节点核对。不要从管理节点 IP 或地址池大小推断 VM 的 CIDR。
- 若没有路由模板，请先看市场候选。市场 ID、模板 ID、VR ID、成员 VM ID 和 VNet ID 分属不同对象，即使数字相同也要分别核实。

## 2. 在公网服务器上核对原有 frps

不要覆盖原有 frps 配置，也不要复制另一台电脑的 frpc 代理段。包含 serverAddr、serverPort、[[proxies]] 的文件属于客户端。服务端通常配置 bindPort。

```bash
frps --version
# 路径替换为当前进程实际加载的服务端 TOML
python3 deploy/check_frps.py /etc/frp/frps.toml
```

可选参数 `--port 28180` 只检查候选 TCP 入口与静态 allowPorts、控制端口及常用虚拟主机端口的关系。它不连接服务、不读取令牌来源文件、不检查实时占用、不显示令牌。退出码 0 仅表示静态检查未发现明确阻碍，1 表示有待核实项，2 表示文件不可读、格式或参数有误。要求 Python 3.11+，仅支持原生 TOML。旧版 INI、容器环境变量、模板展开和插件鉴权请在部署端核对实际生效值。

| 核对项 | 处理方法 |
| --- | --- |
| 版本 | 客户端固定为 v0.72.1。优先在相同版本上验证。旧服务端先评估兼容性，避免直接覆盖在线程序 |
| 认证 | 若示例中的空值只是脱敏，请将已有非空令牌安全地放到新 VR 的 frps.token。若实际服务端和客户端使用空令牌，先安排统一换密，或在不同控制端口部署独立的带认证实例，避免中断其他客户端 |
| TLS | 代理会校验 frps 证书。使用 IP 连接需要证书 SAN 中有对应 IP。使用域名需解析正确并匹配证书。私有 CA 在 agent.toml 设置 frps_ca。默认临时证书通常无法通过验证。已有客户端可连接并不意味着证书满足此要求 |
| 公网入口 | 在服务端为新 VR 预留独立端口，确保与已有客户端无冲突，并核对 allowPorts、云安全组、防火墙和允许来源。控制台只知道本平台登记的规则 |
| 现有客户端 | 变更共享 token、证书或允许端口范围前，先确认所有现有客户端的影响并安排变更窗口。不要在未明确影响时重启生产 frps |

## 3. 准备路由模板

已有合适的 `VROUTER=YES` 模板时跳过导入。没有时从 Sunstone 的应用市场选择受信任的 OpenNebula Virtual Router 应用，并下载到目标集群可用的镜像数据存储中。也可在终端使用下列命令。仅对核实过的市场应用执行一次导入。

```bash
onemarketapp list | grep -Ei 'vrouter|virtual[ _-]?router'
onedatastore list
read -r -p "已核实的市场应用 ID " APP_ID
read -r -p "目标 IMAGE 数据存储 ID " IMAGE_DS_ID
onemarketapp export "$APP_ID" vr-frpc-base -d "$IMAGE_DS_ID"
oneimage list
onetemplate list
```

等待镜像 READY，再次执行第 1 节脚本并核对模板 ID。仅靠名称匹配不能证明是路由模板。不要用普通业务模板代替。确认模板架构、镜像、SSH 公钥、上下文及所需用户输入。

## 4. 创建单节点 VRouter

先用 `onevrouter list` 确认没有可复用的路由器。已有 VR 时不要重复创建。可通过 Sunstone 虚拟路由器模板向导完成，也可在上面的 Bash 会话逐项执行。以下示例使用单网卡，不申请浮动 IP，已有默认网关保持不变。

```bash
read -r -p "目标 VNet ID " VNET_ID
read -r -p "已验证的路由模板 ID " VR_TEMPLATE_ID
if [[ "$VNET_ID" =~ ^[0-9]+$ && "$VR_TEMPLATE_ID" =~ ^[0-9]+$ ]]; then
    onevrouter create <<VR
NAME = "vr-frpc-pilot"
TEMPLATE_ID = "$VR_TEMPLATE_ID"
NIC = [ NETWORK_ID = "$VNET_ID", FLOATING_IP = "NO" ]
VR
fi
onevrouter list
```

创建 VR 对象后还需要实例化一个成员。在交互式终端中填写模板输入，复用已有 NAT 的环境不应再开启 DHCP、网关接管、额外的 NAT 转发或浮动地址。按模板设置 SSH 公钥和必要的网络上下文。不要在模板中放置 frps 令牌或代理密钥。

```bash
read -r -p "上一步创建的 VR ID " VR_ID
onevrouter instantiate "$VR_ID" "$VR_TEMPLATE_ID" --hold
onevrouter show "$VR_ID"
onevm list
```

查看 VR 关联的成员 VM ID，并在本机检查 `onevm show` 输出。确认该 ID 属于正确的 VR，状态为 HOLD、网卡及网络服务符合预期，再释放该成员。

```bash
read -r -p "已核实的成员 VM ID " MEMBER_ID
onevm show "$MEMBER_ID"
```

```bash
onevm release "$MEMBER_ID"
onevm list
```

如果实例创建失败，先检查是否已生成 VR 或成员，避免重复分配。等待成员进入 ACTIVE/RUNNING。在同一 VNet 创建或选择一台已获准的测试 VM。不要把业务 VM 的默认网关改成这台 VR。

## 5. 在安装代理前核实路径

1. 登录成员 VM，检查 `ip -4 addr` 和 `ip route`。从该实例确认可解析管理域名及 frps 主机名，能访问管理节点的 HTTPS 和 frps 控制端口。若私网没有出站路由，先与网络管理员确认受控的出站路径。
2. 核实成员 VM 可以访问测试 VM 的目标服务，检查服务监听地址和安全组。初次测试建议选择已有访问控制的测试 Web 服务。
3. 在 Frontend 再运行第 1 节脚本，取得 VR ID、成员 VM ID、UID 和网段。对照 [部署说明](deploy.md) 第 1、3、4 节安装控制器和代理。复用 frps 时跳过该文档的新建公网节点步骤，也不要为原服务重新生成令牌。
4. 控制器和代理中 server 保持一致。代理的 server_port 等于现有服务端的 bindPort。仅试用一个 TCP 端口时，两端设置相同的 port_min 和 port_max，均填获准的单一公网端口，并将 domain_suffix 设为 ""。代理密钥和 FRP 令牌是两个不同的凭据。
5. 若需改用控制台管理 frps，由已授权的 OpenNebula 管理员在[主机信息列表](deploy.md#frp-hosts)设置地址、控制端口和 Token。保留本地文件，以便恢复。
6. 在独立控制台的「内网映射列表」先保存停用的测试规则，确认公网访问策略后启用。核对运行状态、应用响应和停用后入口关闭情况，同时确认原有客户端不受影响。完成后再接入 FireEdge。

原版 7.4.1 的命令和字段可查阅 [onevrouter CLI](https://github.com/OpenNebula/one/blob/release-7.4.1/src/cli/onevrouter)、[虚拟路由器 API](https://github.com/OpenNebula/one/blob/release-7.4.1/src/rm/api/VirtualRouterAPI.cc) 和 [网络地址分配](https://github.com/OpenNebula/one/blob/release-7.4.1/src/vnm/VirtualNetwork.cc)。
