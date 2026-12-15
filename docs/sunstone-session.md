# 复用 Sunstone 登录状态

适用于同一 HTTPS 源下的 Sunstone 7.4.1 和隧道控制台。启用后，已在 Sunstone 登录的用户打开独立控制台或虚拟路由器的“内网穿透”标签时，无需再次输入账号密码。默认不启用，保持原有独立登录兼容性。

## 配置

在 `controller.toml` 顶层添加以下配置，必须位于所有 `[[routers]]` 段之前：

```toml
fireedge_session_url = "http://127.0.0.1:2616/fireedge/api/user/info"
```

该 URL 必须指向受信任的 FireEdge 会话接口，控制器会向它转发浏览器已有的 `FireedgeToken` Cookie。只允许本机回环 HTTP 或 HTTPS；跨主机部署必须使用系统信任的 HTTPS 证书。不要填写用户可控的地址、用户名密码、查询参数或 URL fragment。

1. 保留原有 `operators`、`vm_owners`、VNet 和代理密钥等配置。
2. FireEdge 与控制台使用相同的浏览器源，例如 `https://cloud.example.com/fireedge/sunstone` 与 `https://cloud.example.com/one-tunnel/`。反向代理不得移除控制台请求中的 Cookie。
3. 确认 FireEdge 的 HttpOnly `FireedgeToken` Cookie 路径为 `/`，可随同源控制台请求发送。
4. 重启控制台服务 `systemctl restart one-tunnel`，然后刷新页面。无需重启 FireEdge、清除 Cookie 或重新登录。

`GET /one-tunnel/api/auth` 应返回：

```json
{"mode": "sunstone", "login_url": "/fireedge/sunstone"}
```

删除 `fireedge_session_url` 并重启控制台，可恢复原有独立登录模式。

## 身份验证与退出

- 浏览器自动携带已有的 HttpOnly Cookie；前端不读取密码或令牌，不调用登录接口，不创建独立控制台会话。
- 控制器每次请求调用固定 FireEdge `user/info` 接口，从 `data.USER` 获取经验证的 UID 和名称，再检查 `routers.operators`。客户端传入的 UID、用户名、独立控制台 Cookie 或 Bearer 都不能替代有效 Sunstone 会话。
- 主机配置还要求经验证的 UID 为 0、主组 GID 为 0 或 GROUPS.ID 包含组 0。仅凭用户名、页面视图或请求头不能取得管理员权限。组资格撤销后，后续写入会被拒绝。
- 不复制 FireEdge 的 JWT 签名密钥，不缓存认证结果、不修改或延长 Sunstone 会话。退出或到期后，下次控制台请求返回 401；未获路由器授权的账号返回 403；验证接口不可用或响应异常时返回 503，不允许匿名访问。
- 单独登录接口 `POST api/session` 返回 403，单独退出接口 `DELETE api/session` 返回 409。登录和退出统一在 Sunstone 操作，控制台只保留返回 Sunstone 的链接。
- 会话失效时页面不显示另一套账号密码表单。服务端不主动清除现有 Cookie。
- 路由器同步接口仍使用各路由器独立的代理密钥，不依赖浏览器会话。
- 原有写请求必须携带 `X-One-Tunnel: 1` 的要求不变。

## 回归测试

默认测试不依赖真实凭据：

```sh
python3 -m unittest discover -v
```

可选浏览器测试需要 Python Playwright 和 Chromium。它使用模拟 FireEdge、模拟 OpenNebula 和一个预置的 HttpOnly 测试 Cookie，不读取真实浏览器 Cookie，不重新登录或注销真实用户：

```sh
python3 -m pip install playwright
python3 -m playwright install chromium --only-shell
python3 -m tests.sso_ui
```

可用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE=/path/to/chromium` 指定已有浏览器；设置 `SSO_UI_ARTIFACT_DIR=/path/to/artifacts` 时保存模拟页面截图，默认不写截图。

测试覆盖独立页、页面刷新、父页内 iframe、iframe 刷新、无额外登录 POST、Cookie 不可被 JavaScript 读取、会话撤销、伪造身份拒绝、账号停用、用户 ID 0、原有路由器权限和代理同步。上述模拟测试不替代现场对实际 FireEdge 会话、证书和反向代理配置的验收。
