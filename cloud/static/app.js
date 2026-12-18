const $ = (s) => document.querySelector(s);
const esc = (value) =>
  String(value).replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const icon = (name) =>
  `<svg class="ico" aria-hidden="true"><use href="/icons.svg#${name}"/></svg>`;
const pages = {
  home: ["layout-dashboard", "资源概览"],
  nodes: ["server", "GPU 节点"],
  containers: ["box", "容器管理"],
  logs: ["scroll-text", "操作日志"],
};
let data,
  page = "home",
  range = 3600,
  busy = false,
  toastTimer,
  expanded = new Set();
const dialog = $("dialog");
const nodes = () => data.nodes;
const online = () => nodes().filter((n) => !n.error);
const containers = () =>
  nodes().flatMap((n) => n.containers.map((c) => ({ ...c, node: n })));
const free = (n) =>
  n.gpus.filter((g) => !n.containers.some((c) => c.gpu === g.id));
const model = (g) => esc(g.name.replace(/^NVIDIA /, ""));
const time = (ts, seconds = true) =>
  new Date(ts * 1000).toTimeString().slice(0, seconds ? 8 : 5);
const avg = (items, key) =>
  Math.round(
    items.reduce((total, g) => total + g[key], 0) / Math.max(1, items.length),
  );
const badge = (label, ok) =>
  `<span class="status ${ok ? "" : "off"}"><i></i>${esc(label)}</span>`;
const btn = (a, label, i = "", cls = "", attrs = "") =>
  `<button class="${cls}" data-act="${a}" ${attrs}>${i ? icon(i) : ""}${label}</button>`;
const empty = (text) => `<div class="empty">${text}</div>`;
const table = (head, rows) =>
  `<div class="scroll"><table><thead><tr>${head.map((h) => `<th>${h}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table></div>`;
const note = (msg) => {
  $("#toast").textContent = msg;
  $("#toast").className = "show";
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => ($("#toast").className = ""), 3200);
};
async function load(command) {
  const response = await fetch(
    command ? "/api/action" : "/api/state",
    command
      ? {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(command),
        }
      : {},
  );
  const value = await response.json();
  if (!response.ok) throw Error(value.error);
  const { password, invitation, ...state } = value;
  if (command || !busy) {
    data = state;
    render();
  }
  return invitation || password;
}
function render() {
  if (!data) return;
  if (location.hash === "#ssh") history.replaceState(history.state, "", "#containers");
  page = Object.hasOwn(pages, location.hash.slice(1))
    ? location.hash.slice(1)
    : "home";
  const label = pages[page][1];
  $("#page").textContent = label;
  $("#mode").innerHTML = data.demo
    ? '<span class="demo">演示模式</span>'
    : "管理模式";
  $("nav").innerHTML =
    "<small>工作空间</small>" +
    Object.entries(pages)
      .map(
        ([id, [i, title]]) =>
          `${id === "logs" ? "<small>系统</small>" : ""}<a class="${page === id ? "active" : ""}" href="#${id}">${icon(i)}${title}</a>`,
      )
      .join("");
  const add = btn("add", "添加节点", "plus", page === "nodes" ? "primary" : "");
  const create = btn("create", "创建容器", "box", "primary");
  const actions = {
    home: add + create,
    nodes: add,
    containers: create,
    logs: "",
  };
  const latest = Math.max(0, ...nodes().map((n) => n.updated));
  $("main").innerHTML =
    `<div class="heading"><div><h1>${label}</h1><div class="sub">${page === "home" ? `<i class="dot"></i>每 15 秒自动采集${latest ? "　·　最近更新 " + time(latest) : ""}` : { nodes: "展开节点查看每张 GPU 的运行指标", containers: "仅显示由 AutoGPU 管理的 Docker 容器", logs: "最近 100 条管理员操作记录" }[page]}</div></div><div class="actions">${actions[page]}</div></div>` +
    {
      home: overview,
      nodes: nodePanel,
      containers: containerPanel,
      logs: logs,
    }[page]();
  if (page === "home") drawChart();
}
function overview() {
  const cards = online().flatMap((n) => n.gpus),
    total = nodes().flatMap((n) => n.gpus).length;
  const available = online().reduce((s, n) => s + free(n).length, 0),
    assigned = cards.length - available,
    offline = total - cards.length;
  const running = containers().filter(
    (c) => c.state === "running" && !c.node.error,
  ).length;
  const values = [
    ["server", "在线节点", online().length, `/ ${nodes().length}`, "blue"],
    ["cpu", "GPU 总数", total, "张", "purple"],
    ["box", "运行中容器", running, "个", "teal"],
    [
      "activity",
      "平均 GPU 利用率",
      cards.length ? avg(cards, "util") : "—",
      "%",
      "orange",
    ],
  ];
  return `<div class="stats">${values.map(([i, title, v, unit, color]) => `<div class="card metric"><div><div class="muted">${title}</div><strong>${v}</strong><span>${unit}</span></div><div class="tile ${color}">${icon(i)}</div></div>`).join("")}</div>
    <div class="charts"><section class="card"><div class="bar"><h2>资源使用趋势</h2><div class="segments">${[
      [900, "15 分钟"],
      [3600, "1 小时"],
      [21600, "6 小时"],
    ]
      .map(([v, t]) =>
        btn("range", t, "", range === v ? "selected" : "", `data-value="${v}"`),
      )
      .join("")}</div></div>
    <div class="legend"><span><i></i>GPU 利用率</span><span><i></i>显存占用率</span></div><div class="plot"><canvas></canvas><div id="tip"></div></div></section>
    <section class="card allocation"><div class="bar"><h2>GPU 分配情况</h2>${btn("allocate", "分配", "plus", "link")}</div>
    <div class="allocation-body"><div class="ring" style="background:conic-gradient(var(--blue) ${(100 * assigned) / (total || 1)}%, var(--green) 0 ${(100 * cards.length) / (total || 1)}%,#e5eaf2 0)"><div><strong>${total}</strong>GPU 总数</div></div>
    <div class="counts">${[
      ["已分配", assigned],
      ["可分配", available],
      ["离线", offline],
    ]
      .map(([t, v]) => `<div><i></i>${t}<b>${v}</b></div>`)
      .join("")}</div></div></section></div>${nodePanel()}`;
}
function drawChart() {
  const canvas = $("canvas"),
    tip = $("#tip"),
    ctx = canvas.getContext("2d");
  const w = canvas.clientWidth,
    h = canvas.clientHeight,
    dpr = devicePixelRatio;
  canvas.width = w * dpr;
  canvas.height = h * dpr;
  ctx.scale(dpr, dpr);
  const end = data.history.at(-1)?.[0] || Date.now() / 1000,
    start = end - range,
    width = w - 54,
    height = h - 40;
  const points = data.history.filter((p) => p[0] >= start && p[1] !== null);
  const x = (t) => 38 + ((t - start) * width) / range,
    y = (v) => 10 + ((100 - v) * height) / 100;
  ctx.font = "11px system-ui";
  ctx.fillStyle = "#8390a5";
  ctx.textAlign = "right";
  for (let v = 0; v <= 100; v += 25) {
    ctx.fillText(v + "%", 31, y(v) + 4);
    ctx.setLineDash([3, 4]);
    ctx.strokeStyle = "#e1e6ef";
    ctx.beginPath();
    ctx.moveTo(38, y(v));
    ctx.lineTo(w - 16, y(v));
    ctx.stroke();
  }
  ctx.textAlign = "center";
  ctx.setLineDash([]);
  const labels = width > 400 ? 5 : 3;
  for (let j = 0; j <= labels; j++) {
    const t = start + (j * range) / labels;
    ctx.fillText(time(t, false), x(t), h - 5);
  }
  if (!points.length) {
    ctx.fillText("暂无在线 GPU 数据", w / 2, h / 2);
    return;
  }
  const step = Math.max(1, Math.ceil(points.length / 78));
  const series = [];
  for (let i = 0; i < points.length; i += step) {
    const bucket = points.slice(i, i + step);
    series.push([bucket.at(-1)[0], avg(bucket, 1), avg(bucket, 2)]);
  }
  for (const [k, color] of [
    [1, "#426bfa"],
    [2, "#15b99a"],
  ]) {
    const path = new Path2D();
    let px, py;
    for (const p of series) {
      let a = x(p[0]),
        b = y(p[k]);
      if (px === undefined) path.moveTo(a, b);
      else path.bezierCurveTo((a + px) / 2, py, (a + px) / 2, b, a, b);
      px = a;
      py = b;
    }
    ctx.strokeStyle = color;
    ctx.lineWidth = 2.2;
    ctx.stroke(path);
    path.lineTo(px, y(0));
    path.lineTo(x(series[0][0]), y(0));
    path.closePath();
    const fill = ctx.createLinearGradient(0, 0, 0, h);
    fill.addColorStop(0, color + "38");
    fill.addColorStop(1, color + "02");
    ctx.fillStyle = fill;
    ctx.fill(path);
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(px, py, 3, 0, Math.PI * 2);
    ctx.fill();
  }
  canvas.onmousemove = (e) => {
    const p = series.reduce((a, b) =>
      Math.abs(x(a[0]) - e.offsetX) < Math.abs(x(b[0]) - e.offsetX) ? a : b,
    );
    tip.textContent = `${time(p[0])}\nGPU ${p[1]}% · 显存 ${p[2]}%`;
    tip.style.left = Math.max(0, Math.min(w - 160, x(p[0]) - 70)) + "px";
    tip.style.display = "block";
  };
  canvas.onmouseleave = () => (tip.style.display = "none");
}
function meter(v, color = "") {
  return `<div class="meter ${color}"><div><span style="width:${Math.min(100, v)}%"></span></div>${v}%</div>`;
}
function nodePanel() {
  const list = page === "home" ? nodes().slice(0, 5) : nodes();
  const rows = list
    .map((n) => {
      const open = expanded.has(n.id),
        util = avg(n.gpus, "util"),
        mem = Math.round(
          (100 * avg(n.gpus, "used")) / Math.max(1, avg(n.gpus, "total")),
        );
      const models = [...new Set(n.gpus.map(model))]
        .map((m) => `${m} × ${n.gpus.filter((g) => model(g) === m).length}`)
        .join("<br>");
      return (
        `<tr><td><button class="host" data-act="toggle" data-node="${n.id}">${icon(open ? "chevron-down" : "chevron-right")}<span>${esc(n.name)}<small>${n.agent ? esc(["Agent", n.team].filter(Boolean).join(" · ")) : esc(n.host)}</small></span></button></td><td>${badge(n.pending || n.revoked ? n.error : n.error ? "离线" : "在线", !n.error)}</td><td>${models}</td><td>${n.error ? "—" : meter(util)}</td><td>${n.error ? "—" : meter(mem, "green")}</td><td>${n.containers.length}</td><td>${btn("toggle", open ? "收起" : "详情", "", "link", `data-node="${n.id}"`)}</td></tr>` +
        (open
          ? `<tr><td colspan="7" class="detail">${n.error ? `<div class="error">${esc(n.error)}</div>` : n.gpus.map((g, index) => `<div class="gpu"><b>GPU ${index} · ${model(g)}</b><span>${g.util}% 负载</span><span>${(g.used / 1024).toFixed(1)} / ${g.total / 1024} GB</span><span>${g.temp} °C</span><span>${g.power ?? "—"} W</span>${esc(n.containers.find((c) => c.gpu === g.id)?.name || "未分配")}</div>`).join("")}<div class="actions">${n.agent && n.updated ? `<span class="sub">最近上报 ${time(n.updated)}</span>` : ""}${n.agent && !n.pending && !n.revoked ? btn("revoke", "吊销凭证", "key-round", "danger", `data-node="${n.id}"`) : ""}${btn("remove", n.pending ? "取消注册" : "移除节点", "trash-2", "danger", `data-node="${n.id}"`)}${!n.error && free(n).length ? btn("create", "创建容器", "plus", "", `data-node="${n.id}"`) : ""}</div></td></tr>`
          : "")
      );
    })
    .join("");
  return `<section class="card"><div class="bar"><h2>节点列表 <em>${nodes().length}</em></h2>${page === "home" ? '<a href="#nodes">查看全部 ' + icon("arrow-right") + "</a>" : ""}</div>${rows ? table(["节点名称 / IP", "状态", "GPU 配置", "GPU 利用率", "显存占用", "容器数", "操作"], rows) : empty("暂无节点，请先添加 Linux 主机")}</section>`;
}
function endpoint(c) {
  if (c.publicPort) return { host: c.node.gateway, port: c.publicPort, type: "公网" };
  if (!c.internal) return { host: c.host, port: c.port, type: "内网" };
  return null;
}
function containerPanel() {
  const rows = containers()
    .map((c) => {
      const attr = `data-node="${c.node.id}" data-id="${esc(c.id)}"`,
        run = c.state === "running";
      const gpu = c.node.gpus.findIndex((g) => g.id === c.gpu);
      const action = (id, t) =>
        btn(id, t, "", id === "rm" ? "link danger" : "link", attr);
      const dest = endpoint(c);
      const address = dest ? `${esc(dest.host)}:${esc(dest.port)}<small>${dest.type}${!run || c.node.error ? " · 暂停" : ""}</small>` : "公网已关闭";
      return `<tr><td><b>${esc(c.name)}</b><small>${esc(c.image)}</small></td><td>${esc(c.node.name)}</td><td>GPU ${gpu}</td><td>${badge(c.node.error ? "未知" : run ? "运行中" : c.state === "exited" ? "已停止" : c.state, run && !c.node.error)}</td><td>${address}</td><td><div class="actions">${c.node.error ? "—" : run ? action("ssh", "SSH") + action("restart", "重启") + action("stop", "停止") + action("rm", "删除") : action("start", "启动") + action("rm", "删除")}</div></td></tr>`;
    })
    .join("");
  return `<section class="card">${rows ? table(["容器", "节点", "显卡", "状态", "SSH 地址", "操作"], rows) : empty("暂无受管容器")}</section>`;
}
function logs() {
  return `<section class="card">${data.events.length ? table(["时间", "操作", "对象", "结果"], data.events.map((e) => `<tr><td>${new Date(e.ts * 1000).toLocaleString("zh-CN")}</td><td>${esc(e.action)}</td><td>${esc(e.subject)}</td><td>${esc(e.result)}</td></tr>`).join("")) : empty("暂无操作记录")}</section>`;
}
function popup(title, body, submit = "", danger = false) {
  dialog.innerHTML = `<form><div class="bar"><h2>${title}</h2><button type="button" data-act="close" class="plain" aria-label="关闭">${icon("x")}</button></div><div class="fields">${body}<div id="problem" role="alert"></div></div>${submit ? `<footer><button type="button" data-act="close">取消</button><button type="submit" class="primary ${danger ? "red" : ""}">${submit}</button></footer>` : ""}</form>`;
  if (!dialog.open) dialog.showModal();
}
function closeDialog() {
  dialog.close();
  dialog.innerHTML = "";
}
function addForm() {
  if (!data.agentEnabled) return sshForm();
  popup("添加 GPU 节点", `
    <p>在新主机上安装 Agent。节点主动连接管理端，无需开放主机 SSH 端口。请勿在已接入的主机上重复安装。</p>
    <label>节点名称<input name="name" required maxlength="40" placeholder="gpu-node-02"></label>
    <label>分组（可选）<input name="team" maxlength="40" placeholder="例如 杭州实验室"></label>
    <div class="sub">Linux x86_64 · systemd · NVIDIA 驱动 · Docker 与 NVIDIA Container Toolkit · Python 3</div>
    <button type="button" class="link" data-act="ssh-add">使用已有 SSH 管理密钥接入</button>`, "生成安装命令");
  $("dialog form").onsubmit = (e) => {
    e.preventDefault();
    execute({ action: "invite", ...Object.fromEntries(new FormData(e.target)) });
  };
}
function installation(req, invite) {
  const command = `(set -eu; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; curl -fsS '${location.origin}/agent/linux-amd64.tar.gz' -o node.tgz; echo '${invite.sha256}  node.tgz' | sha256sum -c -; tar -xzf node.tgz; sudo bash ./install.sh '${location.origin}')`;
  const copy = (id, text) => `<div class="copy"><code id="${id}">${esc(text)}</code>${btn("copy", "复制", "copy", "", `data-value="${id}"`)}</div>`;
  popup("接入 " + esc(req.name), `
    <label>1. 在新主机执行安装命令</label>${copy("install", command)}
    <label>2. 出现提示后粘贴一次性注册令牌</label>${copy("token", invite.token)}
    <p class="warning">令牌仅显示一次，${time(invite.expires)} 失效。安装会创建有 Docker 权限的专用账号，并启用开机自启动。</p>
    <div id="joining" class="sub">等待节点上报显卡信息…</div>`);
  const status = $("#joining");
  async function check() {
    if (!status.isConnected) return;
    try {
      await load();
      if (!status.isConnected) return;
      const n = nodes().find((item) => item.id === invite.node);
      if (!n || !n.pending || n.error === "令牌已过期") {
        closeDialog();
        note(!n ? "注册已取消" : n.error || `${n.name} 已上线，识别到 ${n.gpus.length} 张显卡`);
        return;
      }
    } catch { status.textContent = "无法查询节点状态，正在重试…"; }
    setTimeout(check, 4000);
  }
  setTimeout(check, 4000);
}
function sshForm() {
  popup(
    "添加 GPU 节点",
    `<p>${data.demo ? "演示模式将创建一个模拟节点，不会连接该地址。" : "使用管理端配置的 SSH 密钥连接，请先按接入指南验证主机身份。"}</p>
    <label>节点名称<input required name="name" maxlength="40" placeholder="gpu-node-04"></label><label>主机内网 IPv4<input required name="host" placeholder="192.168.1.104"></label>
    <label>Linux 管理账号<input name="user" required value="ops"></label><label>主机 SSH 端口<input name="port" type="number" min="1" max="65535" value="22" required></label>`,
    "添加节点",
  );
  $("dialog form").onsubmit = (e) => {
    e.preventDefault();
    execute({ action: "add", ...Object.fromEntries(new FormData(e.target)) });
  };
}
function createForm(node) {
  const candidates = online().filter((n) => free(n).length);
  if (!candidates.length) {
    popup(
      "创建容器",
      `<p>没有可分配的 GPU。可以添加节点，或删除不再使用的已停止容器。</p>${btn("add", "添加节点", "plus", "primary")}`,
    );
    return;
  }
  popup(
    "创建容器",
    `<label>容器名称<input name="name" placeholder="例如 torch-dev" required maxlength="48"></label>
    <label>GPU 节点<select name="node">${candidates.map((n) => `<option value="${n.id}" ${node === n ? "selected" : ""}>${esc(n.name)} · ${free(n).length} 张可用</option>`).join("")}</select></label>
    <label>分配显卡<select name="gpu" required></select></label>
    <label id="access">SSH 访问方式<select name="access"><option value="public">公网网关 · 自动分配端口</option><option value="private">仅内网 / VPN</option><option value="deferred">暂不开启 SSH</option></select></label>
    <label id="private-port">内网 SSH 端口<input name="port" type="number" min="22000" max="22999" required></label>
    <p>CUDA 12.4 · 4 核 CPU · 16 GB 内存<br>创建后生成随机密码。开启 SSH 后可复制登录命令。${data.demo ? "<br>演示模式不会启动真实容器。" : ""}</p>`,
    "创建容器",
  );
  const form = $("dialog form"),
    f = form.elements;
  function selectNode() {
    const n = candidates.find((n) => n.id === Number(f.node.value));
    f.gpu.innerHTML = free(n)
      .map(
        (g) =>
          `<option value="${esc(g.id)}">GPU ${n.gpus.indexOf(g)} · ${model(g)} · ${g.total / 1024} GB</option>`,
      )
      .join("");
    $("#access").hidden = !n.gateway;
    f.access.options[1].hidden = f.access.options[1].disabled = !!n.agent;
    f.access.options[2].hidden = f.access.options[2].disabled = !n.agent;
    f.access.value = n.gateway ? "public" : "private";
    f.access.onchange = () => {
      const useGateway = f.access.value !== "private";
      $("#private-port").hidden = useGateway;
      f.port.disabled = useGateway;
    };
    f.access.onchange();
    let port = 22001;
    while (n.containers.some((c) => c.port === port) || port === n.port) port++;
    f.port.value = port;
  }
  selectNode();
  f.node.onchange = selectNode;
  form.onsubmit = (e) => {
    e.preventDefault();
    const { access, ...values } = Object.fromEntries(new FormData(form));
    execute({ action: "create", ...values, public: access === "public", deferred: access === "deferred" });
  };
}
function connection(c, password) {
  const dest = endpoint(c);
  const cmd = dest && `ssh -p ${dest.port} gpu@${dest.host}`;
  const attr = `data-node="${c.node.id}" data-id="${esc(c.id)}"`;
  const toggle = !c.node.gateway ? "" : c.publicPort
    ? btn("unpublish", "关闭公网 SSH", "", "link danger", attr)
    : btn("publish", "开启公网 SSH", "", "link", attr);
  const row = (title, id, v) =>
    `<label>${title}</label><div class="copy"><code id="${id}">${esc(v)}</code>${btn("copy", "复制", "copy", "", `data-value="${id}"`)}</div>`;
  popup(
    "SSH 登录信息",
    `<b>${esc(c.name)} · ${esc(c.node.name)}</b>
    ${data.demo ? '<p class="warning">模拟实例，仅供演示，无法实际连接。</p>' : ""}
    ${dest ? row(`${dest.type} SSH 命令`, "cmd", cmd) : "<p>当前未开放 SSH。可稍后在此开启公网连接。</p>"}${password ? row("登录密码", "password", password) + `<p>密码仅在此处展示一次，关闭前请保存。请通过安全渠道单独发送给用户。</p>` : `<p>密码仅在创建或重置时展示。重置不会断开现有 SSH 会话。</p>${btn("reset", "重置密码", "key-round", "", `data-node="${c.node.id}" data-id="${esc(c.id)}"`)}`}
    <div class="sub">${c.publicPort ? "通过阿里云网关连接实例，登录账号为 gpu。" : dest ? "用户需要通过局域网或 VPN 访问节点。" : ""}</div>${toggle}`,
  );
}
const confirms = {
  publish: ["开启公网 SSH", "将通过阿里云网关开放此实例的 SSH 服务，现有密码继续有效。"],
  unpublish: ["关闭公网 SSH", "公网 SSH 会话将断开，公网端口将被释放。已有的内网映射不受影响。"],
  revoke: ["吊销节点凭证", "该节点将断开管理连接并释放所有公网端口，主机上的容器会继续运行。恢复接入需重新注册。"],
  remove: ["移除节点", "停止采集该节点，主机上的服务将继续运行。"],
  stop: ["停止容器", "正在运行的任务会中断，显卡仍会为此容器保留。"],
  restart: ["重启容器", "进行中的训练和 SSH 连接将中断。"],
  reset: ["重置密码", "旧密码将失效，已登录的会话不受影响。新密码只显示一次。"],
};
async function execute(req) {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  if ($("#problem")) $("#problem").textContent = "正在执行，请稍候…";
  try {
    const secret = await load(req);
    closeDialog();
    if (req.action === "invite") return installation(req, secret);
    if (secret || req.action === "publish" || req.action === "unpublish") {
      const c = containers().find(
        (c) =>
          c.node.id === Number(req.node) &&
          (req.id ? req.id === c.id : c.name === req.name),
      );
      if (!c) throw Error("容器状态发生变化，请刷新后查看");
      connection(c, secret);
    } else note(req.action === "refresh" ? "数据已刷新" : "操作成功");
  } catch (err) {
    if ($("#problem")) $("#problem").textContent = err.message;
    else note(err.message);
  } finally {
    busy = false;
    document.body.classList.remove("busy");
  }
}
document.addEventListener("click", async (e) => {
  if (e.target.closest("nav a,.logo")) document.body.classList.remove("menu");
  const el = e.target.closest("[data-act]");
  if (!el) return;
  e.preventDefault();
  if (busy) return;
  const { act, node, id, value } = el.dataset,
    n = data?.nodes.find((n) => n.id === Number(node));
  const c = id && containers().find((c) => c.id === id && c.node === n);
  if (act === "menu") {
    document.body.classList.toggle("menu");
    if ($("canvas")) drawChart();
  }
  if (act === "refresh") execute({ action: "refresh" });
  if (act === "close") closeDialog();
  if (act === "add") addForm();
  if (act === "ssh-add") sshForm();
  if (act === "create" || act === "allocate") createForm(n);
  if (act === "range") {
    range = Number(value);
    render();
  }
  if (act === "toggle") {
    if (expanded.has(n.id)) expanded.delete(n.id);
    else expanded.add(n.id);
    render();
  }
  if (act === "help")
    popup(
      "接入指南",
      data.agentEnabled ? `<p>在 GPU 节点页点击添加节点，填写名称并生成安装命令。请在新主机运行命令，按照终端提示输入一次性令牌。</p><p>节点上线后即可创建容器。Agent 使用公网网关，多个实例同时开放 SSH 时需启用独立端口池。</p>` : `<p>1. 在 Linux 节点准备 NVIDIA 驱动、Container Toolkit、Docker、Python 3 和 OpenSSH。</p><p>2. 将仓库的 node/images 目录复制到节点，保留目录名 images，执行</p><code>docker build -t autogpu-ssh:1 images</code><p>3. 从管理端使用专用密钥登录一次，核对并保存主机指纹。按 README 启动管理模式，添加节点。</p><p>4. 创建容器，将 SSH 命令和独立密码交给用户。已接入公网网关的节点可自动分配公网端口，其他节点需内网或 VPN。</p>`,
    );
  if (act === "copy") {
    try {
      await navigator.clipboard.writeText($("#" + value).textContent);
      el.textContent = "已复制";
    } catch {
      $("#problem").textContent = "请选中内容手动复制";
    }
  }
  if (id && !c) return note("容器状态已变化，请刷新");
  if (act === "ssh") connection(c);
  if (act === "start") execute({ action: act, node, id });
  if (act === "rm" || Object.hasOwn(confirms, act)) {
    const target = esc(c ? n.name + " / " + c.name : n.name);
    const req = { action: act, node, id };
    if (act === "rm") {
      const verb = c.state === "running" ? "停止并删除" : "删除";
      popup(
        "删除容器",
        `<div style="overflow-wrap:anywhere">将${verb} <b>${target}</b>，文件无法恢复。</div>`,
        "确认删除",
        true,
      );
      req.confirm = c.name;
    } else {
      const [title, msg] = act === "remove" && n.agent
        ? [n.pending ? "取消注册" : "移除节点", "节点凭证和未使用的令牌将失效。主机上的文件和服务会保留。"]
        : confirms[act];
      popup(title, `<b>${target}</b><p class="warning">${msg}</p>`, title, true);
    }
    $("dialog form").onsubmit = (e) => {
      e.preventDefault();
      execute(req);
    };
  }
});
dialog.oncancel = (e) => {
  e.preventDefault();
  if (!busy) closeDialog();
};
window.addEventListener("hashchange", () => {
  if (dialog.open && !busy) closeDialog();
  render();
});
window.addEventListener("resize", () => {
  if ($("canvas")) drawChart();
});
function sync() {
  if (!busy && !dialog.open)
    load().catch((err) => {
      console.error(err.stack);
      note("无法加载数据，请检查管理端");
    });
}
sync();
setInterval(sync, 15000);
