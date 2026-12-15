import icons from "./icons.js";
const $ = (sel) => document.querySelector(sel);
const root = $("#root"),
  dialog = $("#modal");
const param = new URLSearchParams(location.search);
const embedded = param.get("embed") === "1";
if (embedded) document.body.classList.add("embedded");
let embedToken = "none";
let sharedSession = false;
let view = "rules",
  panel = "mappings",
  state,
  router,
  rid = param.get("router"),
  query = "",
  status = "all",
  proto = "",
  vm = "",
  page = 1,
  limit = 10,
  notice,
  busy = false,
  serial = 0;
const esc = (x) =>
  String(x ?? "").replace(
    /[&<>"']/g,
    (s) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        s
      ],
  );
const i = (n, size = 18) =>
  `<span aria-hidden="true" class="icon s${size}">${icons[n]}</span>`;
const statuses = {
  all: "全部",
  running: "运行中",
  pending: "待同步",
  disabled: "已停用",
  error: "异常",
};
const protocols = ["tcp", "udp", "http", "https"];
const nav = [
  ["rules", "Waypoints", "隧道管理"],
  ["routers", "Router", "虚拟路由器"],
  ["logs", "History", "操作日志"],
];
const date = (ts) =>
  ts
    ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false })
    : "尚无心跳";
const brand = `<div class="brand"><img src="assets/logo.svg" alt="">OpenNebula</div>`;
const iconButton = (action, name, title, attr = "") =>
  `<button class="iconbtn" data-do="${action}" aria-label="${title}" title="${title}" ${attr}>${i(name, 16)}</button>`;
const badge = (s, label) =>
  `<span class="status ${s}"><b></b>${label || statuses[s]}</span>`;
const empty = (text) => `<div class="empty">${i("Unplug", 24)}${text}</div>`;
function toast(text, bad = false) {
  clearTimeout(notice);
  const el = $("#toast");
  el.className = "show " + (bad ? "bad" : "");
  el.innerHTML = i(bad ? "CircleAlert" : "CircleCheck") + esc(text);
  notice = setTimeout(() => (el.className = ""), 3300);
}
async function api(path, method = "GET", data) {
  const res = await fetch("api/" + path, {
    method,
    credentials: "same-origin",
    headers: {
      ...(embedded && !sharedSession ? { Authorization: "Bearer " + embedToken } : {}),
      "X-One-Tunnel": "1",
      "Content-Type": "application/json",
    },
    body: data ? JSON.stringify(data) : undefined,
  });
  const value = await res.json().catch(() => ({}));
  if (!res.ok) {
    if (res.status === 401 && !path.startsWith("session")) login();
    throw Error(value.detail || "连接失败，请稍后重试");
  }
  return value;
}
async function load(refresh = false, auto = false) {
  const token = ++serial;
  try {
    const next = await api("state" + (refresh ? "?refresh=true" : ""));
    if (token !== serial || (auto && paused())) return;
    state = next;
    router =
      state.routers.find((r) => String(r.id) === String(rid)) ||
      (!embedded || rid === null ? state.routers[0] : null);
    if (router) rid = router.id;
    render();
    if (refresh) toast("已同步虚拟路由器和虚拟机资源");
  } catch (err) {
    if (!state && !$("#login"))
      root.innerHTML = `<main>${empty(esc(err.message))}<button class="btn" data-do="refresh">重新连接</button></main>`;
    if (state)
      $("#error").innerHTML =
        `<div class="warning">${i("CircleAlert")}同步失败，当前为上次数据 · ${esc(err.message)}</div>`;
    if (!auto && state) toast(err.message, true);
  }
}
function login() {
  state = null;
  router = null;
  embedToken = "none";
  dialog.close();
  if (sharedSession) {
    root.innerHTML = `<main id="login"><section class="card login">${brand}<h1>Sunstone 会话已失效</h1><p>控制台复用当前浏览器的 Sunstone 登录状态，无需单独登录。请确认已在同一地址登录 Sunstone，然后刷新本页。</p><a class="primary btn" href="/fireedge/sunstone" target="_top">前往 Sunstone</a></section></main>`;
    return;
  }
  root.innerHTML = `<main id="login"><form class="card login">${brand}<h1>登录内网穿透控制台</h1><label>OpenNebula 用户名<input name="username" autocomplete="username" required></label><label>登录令牌<input type="password" name="token" autocomplete="current-password" required></label><p>使用已授权账号的 OpenNebula 登录令牌。会话有效期为 1 小时。</p><div class="formError"></div><button class="primary btn" type="submit">登 录</button></form></main>`;
  $("#login form").onsubmit = async (e) => {
    e.preventDefault();
    const form = e.target;
    try {
      const auth = await api(
        embedded ? "session?api_token=true" : "session",
        "POST",
        Object.fromEntries(new FormData(form)),
      );
      if (embedded) embedToken = auth.bearer;
      form.reset();
      root.innerHTML = "";
      await load();
    } catch (err) {
      form.querySelector(".formError").textContent = err.message;
    }
  };
}
function header() {
  return `<header><div class="wrap">${brand}
 <nav>${nav.map(([id, icon, title]) => `<button data-view="${id}" class="${id === view ? "active" : ""}">${i(icon)}${title}</button>`).join("")}</nav>
 <div class="tools">${state.demo ? '<span class="demo">演示环境</span>' : ""}
 ${state.download ? `<a href="download" class="download" title="下载源码包">${i("Download", 16)}<span>下载源码</span></a>` : ""}
 <button data-do="docs" aria-label="API 文档">${i("BookOpen", 17)}<span>API 文档</span></button>
 <div class="account"><button data-do="account" aria-label="账号信息"><span class="avatar">${esc(state.user[0]?.toUpperCase())}</span><span>${esc(state.user)}</span>${i("ChevronDown", 14)}</button>
 <div id="account" class="popover" hidden><strong>${esc(state.user)} · #${state.uid}</strong><small>OpenNebula ${esc(router?.version || "")}</small>${state.demo ? "<small>演示数据仅用于试用</small>" : sharedSession ? '<small>复用 Sunstone 会话</small><a href="/fireedge/sunstone" target="_top">返回 Sunstone</a>' : '<button data-do="logout">退出登录</button>'}</div></div>
 </div></div></header>`;
}
function topology() {
  const total = new Set(router.targets.map((t) => t.vm_id)).size;
  const connector = `<div class="line"><span>${i("ArrowLeftRight", 16)}</span></div>`;
  const node = (art, title, desc) =>
    `<div class="node"><img src="assets/${art}.svg" alt=""><div><strong>${title}</strong><p>${desc}</p></div></div>`;
  return `<section class="card topology" aria-label="网络拓扑">
 ${node("vms", "内网虚拟机", `<b>${total}</b> 台可用`)}
 ${connector}
 ${node("router", "虚拟路由器", `frpc ${router.frpc ? "v" + esc(router.frpc) : ""} ${router.online ? badge("running", "代理在线") : badge("error", "代理离线")}`)}
 ${connector}
 ${node("edge", "公网服务器", esc(router.server))}
 </section>`;
}
function picker() {
  if (!router) return "";
  if (embedded) return `<span class="selector">${esc(router.name)}</span>`;
  return `<label class="selector">${i("Router", 17)}<span>${esc(router.name)}</span>${i("ChevronDown", 15)}<select aria-label="切换虚拟路由器" id="router">${state.routers.map((r) => `<option value="${r.id}" ${r.id === rid ? "selected" : ""}>${esc(r.name)} · #${r.id}</option>`).join("")}</select></label>`;
}
const panels = [
  ["hosts", "Server", "主机信息列表"],
  ["mappings", "Waypoints", "内网映射列表"],
];

function tabs() {
  return `<div class="workspaceTabs" role="tablist" aria-label="内网穿透">
    ${panels.map(([key, icon, name]) =>
      `<button role="tab" id="tab-${key}" aria-controls="panel-${key}"
        data-panel="${key}" aria-selected="${panel === key}" tabindex="${panel === key ? 0 : -1}">${i(icon, 17)}${name}</button>`,
    ).join("")}
  </div>`;
}
function selectPanel(key) {
  panel = key;
  render();
  $("#tab-" + key)?.focus({ preventScroll: true });
}
function workspace() {
  const body = !router
    ? empty("没有可访问的虚拟路由器，请检查节点绑定和账号授权。")
    : panel === "hosts"
      ? hostList()
      : topology() +
        (!router.synced
          ? `<div class="warning">${i("CircleAlert")}${esc(router.agent_message || (router.frp_host?.error ? "FRP 认证配置无法下发，请前往主机信息列表检查。" : "配置尚未确认，实际转发状态以路由器回报为准。"))}</div>`
          : "") + table();
  if (!state.is_admin && !state.demo) return body;
  return tabs() + panels.map(([key]) =>
    `<div role="tabpanel" id="panel-${key}" aria-labelledby="tab-${key}" ${key === panel ? "" : "hidden"}>${key === panel ? body : ""}</div>`,
  ).join("");
}
function hostList() {
  const hosts = embedded ? [router] : state.routers;
  return `<section class="card list">
    <table class="hosts" aria-label="FRP 主机"><thead><tr>
      <th>frps 主机</th><th>虚拟路由器</th><th>FRP 认证</th><th>代理状态</th><th>内网映射</th><th>操作</th>
    </tr></thead><tbody>${hosts.map(hostRow).join("")}</tbody></table>
  </section>`;
}
function hostRow(r) {
  const auth = r.frp_host;
  const source = state.demo ? "演示环境" : auth.managed ? "控制台管理" : "路由器本地";
  const active = r.rules.filter((t) => t.enabled);
  const running = active.filter((t) => t.status === "running").length;
  const sync = auth.connection_message ? auth.connection_message
    : auth.error ? "配置无法下发"
    : !r.synced ? "配置待同步"
    : !active.length ? "无启用映射"
    : running === active.length ? "映射运行正常"
    : `${running} / ${active.length} 条运行中`;
  return `<tr>
    <td><div class="hostName"><span class="symbol blue">${i("Server", 19)}</span>
      <div><strong>${esc(r.server)}</strong><small>${auth.server_port ? "控制端口 " + auth.server_port : "控制端口未上报"}</small></div></div></td>
    <td data-label="虚拟路由器"><div>${esc(r.name)} · #${r.id}<small>成员 VM #${r.member_id}</small></div></td>
    <td data-label="FRP 认证"><div>Token<small>${source}</small></div></td>
    <td data-label="代理状态"><div>${badge(r.online ? "running" : "error", r.online ? "代理在线" : "代理离线")}
      <small class="${auth.error || auth.connection_message ? "error" : ""}">${esc(sync)}</small></div></td>
    <td data-label="内网映射"><button class="link" data-rid="${r.id}" aria-label="查看 ${esc(r.name)} 的内网映射">${r.rules.length} 条 ${i("ArrowRight", 15)}</button></td>
    <td><button class="btn" data-do="host-auth" data-host="${r.id}">${i("ShieldCheck", 16)}${state.is_admin ? "编辑主机" : "查看主机"}</button></td>
  </tr>`;
}
function hostAuth(r) {
  const host = r.frp_host;
  if (!host) return;
  const summary = info([
    ["虚拟路由器", r.name + " · #" + r.id],
    ["认证来源", state.demo ? "演示环境" : host.managed ? "控制台管理" : "路由器本地"],
    ["最近心跳", date(r.last_seen)],
  ]);
  if (!state.is_admin)
    return modal("FRP 主机信息", summary + "<p>演示环境不接收真实 Token。</p>");
  const local = host.local_server + (host.local_port ? ":" + host.local_port : "");
  modal(
    "编辑 FRP 主机",
    summary +
    (host.connection_message ? `<p class="warning">${esc(host.connection_message)}</p>` : host.error ? '<p class="warning">配置未能下发，请检查代理版本、主机绑定和控制器加密密钥。</p>' : "") +
    (host.managed ? `<label>配置来源<select id="authMode" name="mode">
      <option value="managed">控制台管理</option>
      <option value="local">恢复路由器本地配置</option>
    </select></label>` : "") +
    `<fieldset id="hostFields">
      <div class="hostEndpoint">
        <label>frps 地址<input name="server" required maxlength="253" autocomplete="off" spellcheck="false" value="${esc(r.server)}"></label>
        <label>控制端口<input name="server_port" type="number" min="1" max="65535" required value="${esc(host.server_port)}"></label>
      </div>
      <label>FRP Token<input name="frps_token" type="password" autocomplete="new-password" maxlength="4096" spellcheck="false" required></label>
      <p>请输入域名或 IPv4 地址及对应的 Token。Token 加密保存，每次提交均需重新输入。</p>
    </fieldset>
    <p id="localHint" hidden>将删除控制台保存的配置，恢复连接 ${esc(local)}，使用路由器本地 Token。请先确认本地文件可用。</p>
    <p class="warning">该路由器共有 ${r.rules.length} 条映射。保存后活动映射会重新连接，请确认目标 frps 的证书、端口和域名解析已就绪。</p>`,
    "保存主机",
    async (fd) => {
      const restore = fd.get("mode") === "local";
      const data = restore ? undefined : {
        server: fd.get("server").trim(),
        server_port: Number(fd.get("server_port")),
        member_id: r.member_id,
        token: fd.get("frps_token"),
      };
      await api(`routers/${r.id}/frp-host?version=${host.version}`, restore ? "DELETE" : "PUT", data);
      dialog.querySelector("[name=frps_token]").value = "";
      await load();
      if (state) toast("主机配置已保存，请查看映射同步状态");
    },
  );
  const mode = $("#authMode");
  if (mode) {
    mode.onchange = () => {
      const restore = mode.value === "local";
      $("#hostFields input[type=password]").value = "";
      $("#hostFields").disabled = $("#hostFields").hidden = restore;
      $("#localHint").hidden = !restore;
    };
  }
}
function render() {
  const headings = {
    rules: state.is_admin || state.demo ? "内网穿透" : "内网映射列表",
    routers: "虚拟路由器",
    logs: "操作日志",
  };
  if (!state.is_admin && !state.demo) panel = "mappings";
  const rules = view === "rules";
  const mapping = rules && panel === "mappings";
  const focusedTab = document.activeElement?.dataset.panel;
  root.innerHTML =
    header() +
    `<main class="wrap">
 ${embedded ? `<div class="embedbar"><span>${state.demo ? "演示环境" : esc(state.user)}</span><button data-do="docs">API 文档</button>${state.demo ? "" : sharedSession ? '<span>· Sunstone 会话</span>' : '<button data-do="logout">退出控制台</button>'}</div>` : ""}
 <div class="heading"><div><h1>${headings[view]}</h1>${mapping || view === "logs" || (rules && embedded) ? picker() : ""}</div>
 <div class="buttons"><button class="btn" data-do="refresh" aria-label="同步资源">${i("RefreshCw", 16)}<span>同步资源</span></button>
 ${mapping && router ? `<button class="primary btn" data-do="new">${i("Plus")}新建隧道</button>` : ""}
 </div></div><div id="error"></div>
 ${rules ? workspace() : view === "routers" ? routerList() : router ? logs() : empty("没有可访问的虚拟路由器。")}
 <footer>OpenNebula ${esc(router?.version)} <span>·</span> 内网穿透控制台${state.demo ? " <span>·</span> 演示模式不会开放公网端口" : ""}</footer></main>`;
  if (rules && focusedTab) $("#tab-" + panel)?.focus({ preventScroll: true });
  if (mapping && router) {
    $("#search").oninput = (e) => {
      query = e.target.value;
      page = 1;
      rows();
    };
    rows();
  }
}
function table() {
  const count = (key) =>
    router.rules.filter((x) => key === "all" || x.status === key).length;
  return `<section class="card list">
 <div class="toolbar"><div class="tabs">${Object.keys(statuses)
   .filter((k) => k !== "pending" || count(k) || status === k)
   .map(
     (k) =>
       `<button class="${status === k ? "active" : ""}" data-tab="${k}">${statuses[k]}<em>${count(k)}</em></button>`,
   )
   .join("")}</div>
 <div class="filters"><label class="search">${i("Search", 17)}<input type="search" id="search" placeholder="搜索名称、IP 或端口" aria-label="搜索隧道" value="${esc(query)}"></label>
 <button class="btn ${proto || vm ? "selected" : ""}" data-do="filter">${i("SlidersHorizontal", 16)}筛选${proto || vm ? " · " + (Number(!!vm) + Number(!!proto)) : ""}</button></div></div>
 <div id="rows"></div></section>`;
}
function symbol(t) {
  const graphic =
    t.local_port === 22
      ? ["SquareTerminal", "violet"]
      : t.local_port === 3389
        ? ["Monitor", "blue"]
        : /git/i.test(t.name)
          ? ["GitBranch", "orange"]
          : /文件|file/i.test(t.name)
            ? ["FolderClosed", "yellow"]
            : /监控|grafana/i.test(t.name)
              ? ["ChartNoAxesCombined", "green"]
              : t.protocol === "udp"
                ? ["Network", "cyan"]
                : t.protocol === "http"
                  ? ["PanelTop", "violet"]
                  : t.protocol === "https"
                    ? ["Globe", "blue"]
                    : ["Server", "cyan"];
  return `<span class="symbol ${graphic[1]}">${i(graphic[0], 19)}</span>`;
}
function row(t) {
  const attr = `data-id="${t.id}"`;
  return `<tr ${attr}>
  <td><button class="name" data-do="details">${symbol(t)}<strong>${esc(t.name)}</strong></button></td>
  <td class="protocol"><span class="proto ${t.protocol}">${t.protocol.toUpperCase()}</span></td>
  <td class="target"><div>${esc(t.vm_name)}</div><small>${esc(t.ip)}:${t.local_port}</small></td>
  <td class="public"><div><span>${esc(t.public)}</span>${iconButton("copy", "Copy", "复制公网入口")}</div></td>
  <td class="state"><button data-do="details" title="${esc(t.message || "查看详情")}">${badge(t.status)}${t.message ? i("CircleAlert", 14) : ""}</button></td>
  <td class="switchCell"><button role="switch" class="switch" aria-checked="${t.enabled}" aria-label="${t.enabled ? "停用" : "启用"}${esc(t.name)}" data-do="switch"></button></td>
  <td class="actionCell"><div class="actions">${iconButton("edit", "PencilLine", "编辑隧道")}${iconButton("delete", "Trash2", "删除隧道")}</div></td>
 </tr>`;
}
function rows() {
  let filtered = router.rules.filter(
    (t) =>
      (status === "all" || t.status === status) &&
      (!proto || t.protocol === proto) &&
      (!vm || String(t.vm_id) === vm) &&
      [t.name, t.vm_name, t.ip, t.local_port, t.public, t.protocol]
        .join(" ")
        .toLowerCase()
        .includes(query.trim().toLowerCase()),
  );
  const pages = Math.max(1, Math.ceil(filtered.length / limit));
  page = Math.min(page, pages);
  const shown = filtered.slice((page - 1) * limit, page * limit);
  $("#rows").innerHTML =
    `<table class="rules"><thead><tr>${["隧道名称", "协议", "目标虚拟机", "公网入口", "状态", "启用", "操作"].map((t) => "<th>" + t + "</th>").join("")}</tr></thead><tbody>${shown.map(row).join("")}</tbody></table>
 ${!shown.length ? empty(router.rules.length ? '没有匹配的隧道 <button class="link" data-do="clear">清除筛选条件</button>' : '暂时没有隧道 <button class="link" data-do="new">新建隧道</button>') : ""}
 <div class="pagination"><span>共 ${filtered.length} 条</span>
 <select id="limit" aria-label="每页条数">${[5, 10, 20, 50].map((n) => `<option value="${n}" ${n === limit ? "selected" : ""}>${n} 条 / 页</option>`).join("")}</select>
 ${iconButton("prev", "ChevronLeft", "上一页", page <= 1 ? "disabled" : "")}<b>${page}</b>${pages > 1 ? " / " + pages : ""}${iconButton("next", "ChevronRight", "下一页", page >= pages ? "disabled" : "")}</div>`;
}
function routerList() {
  return `<section class="routerGrid">${
    state.routers
      .map(
        (r) => `<article class="card">
 <h2>${esc(r.name)} ${badge(r.online ? "running" : "error", r.online ? "代理在线" : "代理离线")}</h2>
 ${info([
   ["路由器 ID", r.id],
   ["成员虚拟机 ID", r.member_id],
   ["frpc 版本", r.frpc || "未知"],
   ["公网服务器", r.server],
   ["公网端口范围", r.port_min + " – " + r.port_max],
   ["内网网段", Object.values(r.networks).join("，") || "无"],
   ["最近心跳", date(r.last_seen)],
   ["配置同步", r.synced ? "已确认" : "待确认"],
 ])}
 <button class="btn" data-rid="${r.id}">管理 ${r.rules.length} 条隧道 ${i("ArrowRight", 16)}</button></article>`,
      )
      .join("") || empty("没有已绑定的路由器")
  }</section>`;
}
function logs() {
  return `<section class="card logs">${router.events.map((e) => `<div><strong>${esc(e.action)} · ${esc(e.name)}</strong><span>${esc(e.detail)}</span><small>${esc(e.actor)} · ${date(e.ts)}</small></div>`).join("") || empty("尚无操作记录")}</section>`;
}
function info(pairs) {
  return `<dl>${pairs.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v)}</dd>`).join("")}</dl>`;
}
function modal(title, content, submit = "", fn = null, danger = false) {
  dialog.innerHTML = `<form><div class="modalTop"><h2>${title}</h2>${iconButton("close", "X", "关闭")}</div>
 <div class="body">${content}<div class="formError" role="alert"></div></div>
 ${submit ? `<div class="modalButtons"><button type="button" class="btn" data-do="close">取消</button><button type="submit" class="btn ${danger ? "danger" : "primary"}">${submit}</button></div>` : ""}
 </form>`;
  dialog.querySelector(".modalTop button").type = "button";
  if (!dialog.open) dialog.showModal();
  dialog.querySelector("form").onsubmit = async (e) => {
    e.preventDefault();
    if (!fn || busy) return;
    const btn = e.submitter;
    try {
      busy = true;
      if (btn) btn.disabled = true;
      await fn(new FormData(e.target));
      dialog.close();
    } catch (err) {
      const error = dialog.querySelector(".formError");
      if (error) error.textContent = err.message;
    } finally {
      busy = false;
      if (btn) btn.disabled = false;
    }
  };
}
function form(t) {
  if (!router.targets.length || !router.ready)
    return modal(
      "没有可用目标",
      "<p>请确认路由器实例和虚拟机正在运行，且网卡连接到获准的虚拟网络。</p>",
    );
  const selected = t?.protocol || "tcp";
  modal(
    t ? "编辑隧道" : "新建隧道",
    `<label>隧道名称<input required name="name" maxlength="48" placeholder="例如：开发环境" value="${esc(t?.name)}"></label>
 <label>目标虚拟机与网卡<select name="target" required><option value="">选择虚拟机与内网地址</option>
 ${router.targets.map((v, j) => `<option value="${j}" ${t?.vm_id === v.vm_id && t.nic_id === v.nic_id && t.ip === v.ip ? "selected" : ""}>${esc(v.name)} · ${esc(v.ip)} · NIC ${v.nic_id}</option>`).join("")}</select></label>
 <div class="two"><label>协议<select name="protocol" id="protocol">${protocols
   .filter((p) => router.domain_suffix || p === "tcp" || p === "udp")
   .map(
     (p) =>
       `<option value="${p}" ${selected === p ? "selected" : ""}>${p.toUpperCase()}</option>`,
   )
   .join(
     "",
   )}</select></label><label>内网端口<input type="number" name="local" required min="1" max="65535" value="${t?.local_port || ""}" placeholder="1 – 65535"></label></div>
 <label id="port">公网端口<input type="number" name="remote" min="${router.port_min}" max="${router.port_max}" placeholder="${router.port_min} – ${router.port_max}" value="${t?.remote_port || ""}"></label>
 <label id="domain">公网域名<input name="domain" maxlength="253" placeholder="app.${esc(router.domain_suffix)}" value="${esc(t?.domain)}"></label>
 <label class="check"><input type="checkbox" name="enabled" ${t && !t.enabled ? "" : "checked"}>启用隧道</label>
 <p id="hint"></p>`,
    t ? "保存修改" : "创建隧道",
    async (fd) => {
      const { ip, nic_id, vm_id } = router.targets[Number(fd.get("target"))];
      const data = {
        name: fd.get("name").trim(),
        vm_id,
        nic_id,
        ip,
        protocol: fd.get("protocol"),
        local_port: Number(fd.get("local")),
        remote_port: Number(fd.get("remote")) || null,
        domain: fd.get("domain") || "",
        enabled: fd.has("enabled"),
      };
      await mutate(
        t,
        t ? "PUT" : "POST",
        data,
        t ? "修改已保存" : "隧道已创建",
      );
      reset();
      render();
    },
  );
  function toggle() {
    const web = $("#protocol").value.startsWith("http");
    for (const [sel, off] of [
      ["#port", web],
      ["#domain", !web],
    ]) {
      $(sel).hidden = off;
      $(sel + " input").disabled = off;
      $(sel + " input").required = !off;
    }
    $("#hint").textContent = state.demo
      ? "当前为演示环境，保存后不会实际开放端口。"
      : `经 ${router.name} 向公网发布，请确认已配置访问控制。` +
        (web ? " 域名须解析到 frps，HTTPS 证书由内网服务提供。" : "");
  }
  $("#protocol").onchange = toggle;
  toggle();
}
function filter() {
  const targets = new Map(router.rules.map((t) => [t.vm_id, t.vm_name]));
  modal(
    "筛选隧道",
    `<label>协议<select name="proto"><option value="">全部协议</option>${protocols.map((p) => `<option value="${p}" ${proto === p ? "selected" : ""}>${p.toUpperCase()}</option>`).join("")}</select></label>
 <label>虚拟机<select name="vm"><option value="">全部虚拟机</option>${[...targets].map(([id, n]) => `<option value="${id}" ${String(id) === vm ? "selected" : ""}>${esc(n)} #${id}</option>`).join("")}</select></label><button class="link" type="button" data-do="clear">重置条件</button>`,
    "应用筛选",
    (fd) => {
      proto = fd.get("proto");
      vm = fd.get("vm");
      page = 1;
      render();
    },
  );
}
function details(t) {
  modal(
    "隧道详情",
    `<h3>${esc(t.name)} ${badge(t.status)}</h3>${t.message ? `<p class="warning">${esc(t.message)}</p>` : ""}
 ${info([
   ["隧道 ID", t.id],
   ["虚拟路由器", router.name],
   ["frpc 代理名", `one-${rid}-${t.id}`],
   ["虚拟机", t.vm_name + " · #" + t.vm_id],
   ["虚拟网络", t.network_id + " · NIC " + t.nic_id],
   ["内网地址", t.ip + ":" + t.local_port],
   ["公网入口", t.public],
   ["协议", t.protocol.toUpperCase()],
   ["配置版本", t.version],
   ["最近心跳", date(router.last_seen)],
 ])}
 <button type="button" class="btn" data-do="edit" data-id="${t.id}">${i("PencilLine", 16)} 编辑隧道</button>`,
  );
}
function docs() {
  modal(
    "API 文档",
    `<p>以下路径相对于控制台根目录。写请求需要 <code>X-One-Tunnel: 1</code> 和 JSON 请求体。</p>
 <code>POST api/session?api_token=true</code><p>提交 username 和 token，使用返回的 bearer 作为 Bearer 会话凭证。演示环境无需登录。</p>
 <code>GET api/state</code><p>查询授权路由器、网卡、隧道和最近 200 条操作记录。</p>
 ${state.is_admin ? `<code>PUT / DELETE api/routers/${router?.id ?? "{rid}"}/frp-host?version=…</code><p>管理员可更新 frps 地址、控制端口和 Token，或恢复路由器本地配置。</p>` : ""}
 <code>POST api/routers/${router?.id ?? "{rid}"}/tunnels</code><p>创建隧道。更新、启停、删除分别使用 PUT、PATCH、DELETE，在路径后追加 /{id}?version={version}。</p>
 <a class="link" target="_blank" rel="noopener" href="api/openapi.json">查看 OpenAPI JSON ${i("ExternalLink", 15)}</a>`,
  );
}
function reset() {
  status = "all";
  proto = vm = query = "";
  page = 1;
}
async function mutate(t, method, data, message) {
  const base = "routers/" + router.id + "/tunnels";
  await api(
    t ? base + "/" + t.id + "?version=" + t.version : base,
    method,
    data,
  );
  await load();
  toast(message + (state?.demo ? "" : "，请查看同步状态"));
}
async function action(a, t, btn) {
  switch (a) {
    case "host-auth":
      return hostAuth(state.routers.find((r) => r.id === Number(btn.dataset.host)));
    case "new":
      return form();
    case "details":
      return details(t);
    case "edit":
      return form(t);
    case "delete":
      return modal(
        "删除隧道",
        `<p>确定删除「${esc(t.name)}」？配置同步后，${esc(t.public)} 将停止转发。此操作无法撤销。</p>`,
        "确认删除",
        () => mutate(t, "DELETE", null, "隧道已删除"),
        true,
      );
    case "switch": {
      const change = () =>
        mutate(
          t,
          "PATCH",
          { enabled: !t.enabled },
          t.enabled ? "隧道已停用" : "隧道已启用",
        );
      if (!state.demo)
        return modal(
          t.enabled ? "停用隧道" : "启用隧道",
          `<p>${t.enabled ? "停止转发" : "向公网开放"} ${esc(t.public)} → ${esc(t.ip)}:${t.local_port}？</p>`,
          "确认",
          change,
        );
      btn.disabled = true;
      try {
        await change();
      } finally {
        btn.disabled = false;
      }
      return;
    }
    case "copy":
      try {
        await navigator.clipboard.writeText(t.public);
        toast("公网入口已复制");
      } catch {
        modal("复制公网入口", `<input readonly value="${esc(t.public)}">`);
        dialog.querySelector("input").select();
      }
      return;
    case "refresh":
      btn.disabled = true;
      try {
        await load(true);
      } finally {
        btn.disabled = false;
      }
      return;
    case "filter":
      return filter();
    case "clear":
      dialog.close();
      reset();
      render();
      return;
    case "close":
      if (!busy) dialog.close();
      return;
    case "next":
      page++;
      rows();
      return;
    case "prev":
      page--;
      rows();
      return;
    case "docs":
      return docs();
    case "account":
      $("#account").hidden = !$("#account").hidden;
      return;
    case "logout":
      await api("session", "DELETE");
      login();
      return;
  }
}
document.addEventListener("click", async (e) => {
  const btn = e.target.closest("button");
  if (!e.target.closest(".account") && $("#account"))
    $("#account").hidden = true;
  if (!btn || busy) return;
  const d = btn.dataset;
  if (d.panel) return selectPanel(d.panel);
  if (d.view || d.rid) {
    view = d.view || "rules";
    panel = "mappings";
    if (d.rid) {
      rid = Number(d.rid);
      router = state.routers.find((r) => r.id === rid);
    }
    reset();
    render();
    await load();
  }
  if (d.tab) {
    status = d.tab;
    page = 1;
    render();
  }
  if (d.do) {
    const id = Number(btn.closest("[data-id]")?.dataset.id);
    try {
      await action(
        d.do,
        router?.rules.find((t) => t.id === id),
        btn,
      );
    } catch (err) {
      toast(err.message, true);
    }
  }
});
dialog.addEventListener("cancel", (e) => {
  if (busy) e.preventDefault();
});
dialog.addEventListener("close", () => {
  if (!dialog.open) dialog.replaceChildren();
});
document.addEventListener("keydown", (e) => {
  if (!e.target.dataset?.panel || busy) return;
  const index = panels.findIndex(([key]) => key === panel);
  const n = panels.length;
  const next = {
    ArrowLeft: (index + n - 1) % n, ArrowRight: (index + 1) % n,
    Home: 0, End: n - 1,
  }[e.key];
  if (next === undefined) return;
  e.preventDefault();
  selectPanel(panels[next][0]);
});
document.addEventListener("change", (e) => {
  if (e.target.id === "router") {
    rid = e.target.value;
    reset();
    load();
  }
  if (e.target.id === "limit") {
    limit = Number(e.target.value);
    page = 1;
    rows();
  }
});
function paused() {
  return (
    !state ||
    document.hidden ||
    dialog.open ||
    busy ||
    document.activeElement.matches("input,select") ||
    !$("#account")?.hidden
  );
}
setInterval(() => {
  if (!state?.demo && !paused()) load(false, true);
}, 12000);
async function bootstrap() {
  try {
    const auth = await api("auth");
    sharedSession = auth.mode === "sunstone";
    await load();
  } catch (err) {
    root.innerHTML = `<main>${empty(esc(err.message))}</main>`;
  }
}
bootstrap();
