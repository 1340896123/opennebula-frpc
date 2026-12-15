# 验证记录

本次验证日期为 2026-12-14。已在 Linux x86_64 开发环境执行，未连接客户的生产集群，未在客户网络开放公网端口。

| 项目 | 结果与范围 |
| --- | --- |
| OpenNebula 7.4.1 | 核对官方 release-7.4.1 提交 108d8922c2073b0950281bc3f8ed86782e527fff 的 VirtualRouter、VirtualMachine、User XML-RPC 参数、VROUTER XML 和 FireEdge 详情组件 |
| Sunstone | 原版源码应用补丁后，ResourcesModule 生产构建成功。Webpack 给出两项包大小提示。已渲染新标签组件并核对路由器 ID，浏览器可加载 remoteEntry.js |
| FRP | 官方最新稳定版 v0.72.1，发布于 2026-12-11。Linux amd64 下载包 SHA-256 校验通过，frps 示例配置通过语法验证。安装脚本另含 Linux arm64 官方摘要，未在 arm64 运行 |
| 接口 | 模拟 OpenNebula XML-RPC，验证可见范围、登录和退出、切换、并发版本、删除、冲突、代理授权及 IP 变化 |
| 本机真实转发 | 使用临时 TLS 证书、本机私网地址的目标服务、回环地址上的 frps 和真实 frpc。TCP、UDP、HTTP Host 路由、HTTPS SNI 透传全部收到预期响应。更改端口后 frpc PID 不变，旧端口关闭，替换目标 IP 后代理停止转发 |
| 浏览器 | Chromium 自动化覆盖桌面、手机、嵌入宽度、独立和嵌入登录、创建、编辑、删除、筛选、日志、分页和冲突错误。登录使用模拟 OpenNebula，未运行完整生产 Sunstone |
| 尚需现场验收 | 实际 XML-RPC 访问权限、FireEdge 现有定制、VR 系统启动、网段可达性、安全组、域名证书、外部请求和公网防火墙 |

## 主机管理回归验证

2026-12-15 在 GitHub Actions 的 Linux 隔离环境执行，[查看验证记录](https://github.com/1340896123/opennebula-frpc/actions/runs/49444806164)。OpenNebula XML-RPC 和 FireEdge 会话使用测试环境提供的响应。未连接实际生产集群。

- 验证普通操作员、UID 0、oneadmin 组成员、撤销组权限、路由器授权范围和演示环境只读限制。覆盖配置版本冲突、入口冲突回滚、Token 更新、密文绑定和本地恢复。
- 使用官方 frpc 和两台独立的 frps 进程，分别监听 127.0.0.1 和 127.0.0.2，使用不同控制端口和 Token。验证切换后新入口可访问、原入口关闭，恢复本地配置后原入口可访问。
- Chromium 回归覆盖独立登录、Sunstone 会话、内嵌视图、键盘切换、主机编辑、Token 不回显和窄屏布局。

## 复测

先安装 requirements.txt。默认单元测试覆盖隧道、主机管理、会话和首次接入检查。设置 FRP_DIR 和 TEST_VM_IP 后，额外运行真实 FRP 转发测试。仅在隔离测试机执行，TEST_VM_IP 必须是本机拥有的 RFC1918 IPv4 地址。FRP_DIR 应含同一版本的 frpc 与 frps。测试临时在本机私网地址监听无敏感数据的响应服务。还需要 openssl、可用临时端口与可写项目目录。

```sh
python3 -m unittest discover -v
FRP_DIR=/path/to/frp_0.72.1_linux_amd64 TEST_VM_IP=10.24.0.11 python3 -m unittest tests.test_frp -v
```

可选 UI 测试需要 Python Playwright 和 Chromium。登录测试可用 PLAYWRIGHT_CHROMIUM_EXECUTABLE 指定已有的 Chromium。

```sh
python3 -m pip install playwright
python3 -m playwright install chromium --only-shell
python3 -m tests.ui
python3 -m tests.login_ui
python3 -m tests.sso_ui
```

## 上游资料

- [OpenNebula 发布源码](https://github.com/OpenNebula/one/tree/release-7.4.1)
- [7.4.1 虚拟路由器标签](https://github.com/OpenNebula/one/tree/release-7.4.1/src/fireedge/src/modules/resources/VirtualRouter/Tabs)
- [OpenNebula VRouter 镜像构建参考](https://github.com/OpenNebula/one-apps/tree/v7.4.2/packer/service_VRouter)
- [FRP v0.72.1 官方发布](https://github.com/fatedier/frp/releases/tag/v0.72.1)
- [frpc 配置参考](https://github.com/fatedier/frp/blob/v0.72.1/conf/frpc_full_example.toml)

预编译 FireEdge 模块的上游许可与依赖声明在 fireedge/ResourcesModule/LICENSE 和 NOTICE。UI 图标许可在 console/static/LUCIDE-LICENSE。FRP 二进制由安装脚本从官方发布页获取，源码包不包含代理密钥、数据库或 FRP 可执行文件。
