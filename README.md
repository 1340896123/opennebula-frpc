# OpenNebula 7.4.1 虚拟路由器内网穿透

用户在 Sunstone 的虚拟路由器详情页或独立控制台选择虚拟机和网卡，配置端口或域名。虚拟路由器上的代理管理 frpc，业务虚拟机无需安装客户端。

![隧道管理](docs/dashboard.png)

[首次创建路由器与复用已有 frps](docs/first-router.md) · [新建隧道界面](docs/create.png) · [部署与回滚](docs/deploy.md) · [REST API](docs/api.md) · [Sunstone 会话复用](docs/sunstone-session.md) · [验证记录](docs/verification.md) · [连接失败诊断](docs/connection-troubleshooting.md)

## 主机信息和内网映射

[主机信息列表](docs/admin-hosts.png) · [编辑 FRP 主机](docs/admin-host-form.png)

- **主机信息列表**按虚拟路由器列出 frps 地址、控制端口、认证来源、同步状态和映射数量。管理员可以编辑地址、控制端口和 Token，或恢复路由器本地配置。点击映射数量进入对应列表。
- **内网映射列表**默认打开，沿用现有新建、筛选、启停、编辑和删除功能。Sunstone 内嵌页只展示当前路由器。

只有同时在该路由器 `operators` 中的 OpenNebula 管理员（UID 0 或 oneadmin 组成员）可以维护主机。普通操作员仅显示映射管理。升级时请先更新路由器代理，再安装控制台依赖并更新控制台，详见[主机配置与升级](docs/deploy.md#frp-hosts)。

## 在本机体验

解压后在项目目录中用 Python 3.11 或更新版本运行。Linux、macOS 需要 Python 的 venv 模块。

```sh
sh run-demo.sh
```

打开 <http://127.0.0.1:3000/>。脚本创建 .venv 并安装依赖。演示模式使用本地 SQLite，包含两个模拟路由器和一条故意设置的端口冲突记录。可编辑、筛选、启停和删除演示映射。主机列表只读，不接收真实 Token。该模式无需认证，不连接真实 OpenNebula 或 frps，不能用于生产。Ctrl+C 停止。

## 结构与边界

| 组件 | 职责 |
| --- | --- |
| console | FastAPI、SQLite、中文响应式 UI。读取 OpenNebula XML-RPC，由控制台保存独立的规则和审计记录 |
| fireedge | 适配 7.4.1 的 ResourcesModule、补丁和重建脚本。通过同源 iframe 打开对应路由器的控制台 |
| router | Python 标准库代理和 FRP 安装脚本。轮询 HTTPS、校验计划、启动或热加载 frpc、回报代理状态 |
| deploy | 控制器和代理配置、frps 配置、Nginx 示例、systemd 和 OpenRC 服务单元 |
| tests | 模拟 OpenNebula、真实 FRP 和浏览器回归测试 |

数据流为 **外部访问者 → frps → TLS 隧道 → 虚拟路由器上的 frpc → 虚拟机服务**。HTTP 使用 Host 路由，HTTPS 根据 SNI 透传，由虚拟机服务提供目标域名证书。TCP、UDP 按独立公网端口转发。隧道传输加密不等于公网访问鉴权，应用仍需配置认证和访问控制。

控制台只管理已存在的路由器、运行中的虚拟机和已获准的 IPv4 网卡。服务账户只读，规则不写回 OpenNebula 模板。授权粒度是控制台配置中的路由器操作员、虚拟机所有者及 VNet 白名单，不能用面板可见性代替授权。同一操作员能管理获授权路由器下所有纳入白名单的规则。默认采用独立登录；可选启用 [Sunstone 会话复用](docs/sunstone-session.md)，由服务端验证已有 HttpOnly 会话，独立页和内嵌页均无需再次输入账号密码。

支持为多个 VR 分别指定一个成员实例。尚未实现 Keepalived 主备自动接管、多控制器集群和 IPv6。当前适用于单控制器、单 OpenNebula 区域。正式使用前请在实际 7.4.1 环境完成验收。
