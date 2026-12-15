# FRP 连接失败诊断

“代理在线”仅说明路由器能访问控制台；计划 revision 一致仅说明配置已应用，均不等于 frpc 已登录 frps，更不等于业务应用健康。

代理在启动 frpc 或切换主机之前，使用与 frpc 相同的 CA 和主机名完成严格 TLS 握手检查。不发送 FRP Token，不跳过证书验证。无映射时不连接 frps。

## 错误分类

| 错误码 | 含义 | 处理 |
| --- | --- | --- |
| tls_hostname | 证书身份与连接地址不匹配 | 以 IP 连接必须有相应 IP SAN；以域名连接必须有匹配 DNS SAN |
| tls_trust | 证书链不受信任或本地 CA 文件不可读取 | 检查 agent.toml 的 frps_ca、文件读取权限及服务器完整证书链；不要沿用其他主机的 CA |
| tls_expired | 证书过期或尚未生效 | 更换证书并核对双方时间 |
| tls | 其他 TLS 握手错误 | 检查 frps TLS 配置与兼容性 |
| connect | 无法连接控制端口 | 检查路由器出站网络、地址、端口及防火墙 |
| registration | TLS 可验证但 frpc 长时间未出现预期代理 | 检查 Token、版本和 frps allowPorts；结合服务端日志继续定位 |

错误码由同步接口白名单校验。控制台使用固定说明文本展示，不接受或回显任意 frpc 日志、Token、路径或异常原文。

frpc 管理 API 返回空代理列表不能视为注册成功。启动后保留10秒注册等待时间，超时后缺失的代理显示错误；已有的正常代理不受其他缺失代理影响。同一计划的登录重试不会反复重启 frpc。注册恢复后，上报错误自动清除。

## 安全修复证书

不能通过禁用 TLS 验证解决缺失 SAN 或不受信任的证书。应使用受信任 CA 为实际 frps IP/域名签发包含对应 SAN、serverAuth 用途和有效期的证书，然后在实际生效的 frps 配置中合并：

```toml
transport.tls.force = true
transport.tls.certFile = "/etc/frp/tls/server-fullchain.pem"
transport.tls.keyFile = "/etc/frp/tls/server-key.pem"
```

上述路径为示例。先核对 frps 进程、版本、配置格式和其他客户端的影响，不要覆盖整个配置。将对应 CA 公钥证书安全地分发到路由器，并在 agent.toml 设置 frps_ca；CA 私钥不得分发给公网节点。证书私钥只对服务用户开放读取。

证书修复后还需检查 Token、端口分配、云安全组和业务目标的实际响应。仅从单台机器检测到端口开放，不能代替外部客户端验收。

## 升级和验证

针对本次诊断协议更新，先更新控制台使其接受新增错误码，再更新路由器代理并重启。保留既有配置与凭据。

- `python3 -m unittest discover -v`：空状态、等待时间、错误分类、恢复、重试进程保持、凭据不泄露和 API 错误展示。
- 设置 FRP_DIR 与 TEST_VM_IP 后运行 `python3 -m unittest tests.test_frp -v`：包含真实无 IP SAN 证书拒绝测试，以及 TCP/UDP/HTTP/HTTPS 和主机切换回归。
- `python3 -m tests.sso_ui`：包含主机列表证书错误可见性和窄屏布局测试，不使用真实用户会话。
