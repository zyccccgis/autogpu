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
  disks: ["hard-drive", "数据盘管理"],
  logs: ["scroll-text", "操作日志"],
};
let data,
  page,
  requestId = 0,
  range = 3600,
  busy = false,
  toastTimer,
  expanded = new Set();
const dialog = $("dialog");
const mobile = matchMedia("(max-width: 980px)");
const chartSize = new ResizeObserver(() => {
  if (page === "home") drawChart();
});
const nodes = () => data.nodes;
const online = () => nodes().filter((n) => !n.error);
const containers = () =>
  nodes().flatMap((n) => n.containers.map((c) => ({ ...c, node: n })));
const stopped = (c) => ["exited", "created"].includes(c.state);
const owner = (n, gpu) =>
  n.containers.find((c) => c.gpu === gpu && (!n.releaseOnStop || !stopped(c)));
const free = (n) => n.gpus.filter((g) => !owner(n, g.id));
const attached = (n, disk) => n.containers.find((c) => c.disk === disk);
const dataDisk = (c) => c.node.disks?.find((d) => d.id === c.disk);
const diskName = (c) => dataDisk(c)?.name;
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
  const id = ++requestId;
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
  if (response.status === 401) {
    location.reload();
    return;
  }
  const value = await response.json();
  if (!response.ok) throw Error(value.error);
  const { password, invitation, ...state } = value;
  if (command || (!busy && id === requestId)) {
    data = state;
    render();
  }
  return invitation || password;
}
$("nav").innerHTML = "<small>工作空间</small>" + Object.entries(pages)
  .map(([id, [i, title]]) =>
    `${id === "logs" ? "<small>系统</small>" : ""}<a href="#${id}">${icon(i)}${title}</a>`)
  .join("");

// Only the read-only dashboard is refreshed. Keep controls, focus and scroll
// positions in place, and leave the canvas and its tooltip to drawChart.
function updateView(current, next) {
  if (current.matches(".plot")) return;
  if (current.childNodes.length !== next.childNodes.length) {
    current.replaceChildren(...next.childNodes);
    return;
  }
  for (const [index, fresh] of [...next.childNodes].entries()) {
    const child = current.childNodes[index];
    if (child.isEqualNode(fresh)) continue;
    if (child.nodeType === Node.ELEMENT_NODE && child.cloneNode(false).isEqualNode(fresh.cloneNode(false))) {
      updateView(child, fresh);
    } else {
      child.replaceWith(fresh);
    }
  }
}
function render() {
  if (!data) return;
  if (location.hash === "#ssh") history.replaceState(history.state, "", "#containers");
  const route = location.hash.slice(1);
  const nextPage = Object.hasOwn(pages, route) ? route : "home";
  const navigating = page !== nextPage;
  page = nextPage;
  const label = pages[page][1];
  if (navigating) {
    $("#page").textContent = label;
    for (const link of document.querySelectorAll("nav a")) {
      link.classList.toggle("active", link.hash === "#" + page);
    }
  }
  const add = btn("add", "添加节点", "plus", page === "nodes" ? "primary" : "");
  const create = btn("create", "创建容器", "box", "primary");
  const actions = {
    home: add + create,
    nodes: add,
    containers: create,
    disks: btn("createDisk", "新建数据盘", "plus", "primary"),
    logs: "",
  };
  const latest = Math.max(0, ...nodes().map((n) => n.updated));
  const subtitle = {
    home: latest ? `<i class="dot"></i>更新于 ${time(latest)}` : "",
    containers: `可用 SSH 端口 ${data.sshPorts.free} / ${data.sshPorts.total}`,
  }[page];
  const html = `<div class="heading"><div><h1>${label}</h1>${subtitle ? `<div class="sub">${subtitle}</div>` : ""}</div><div class="actions">${actions[page]}</div></div>` +
    {
      home: overview,
      nodes: nodePanel,
      containers: containerPanel,
      disks: diskPanel,
      logs: logs,
    }[page]();
  const main = $("main");
  if (navigating) {
    chartSize.disconnect();
    main.innerHTML = html;
    if (page === "home") chartSize.observe($("canvas"));
  } else {
    const template = document.createElement("template");
    template.innerHTML = html;
    updateView(main, template.content);
  }
  if (!navigating && page === "home") drawChart();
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
  if (canvas.width !== Math.round(w * dpr)) canvas.width = Math.round(w * dpr);
  if (canvas.height !== Math.round(h * dpr)) canvas.height = Math.round(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  tip.style.display = "none";
  canvas.onmousemove = null;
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
        `<tr><td><button class="host" aria-expanded="${open}" data-act="toggle" data-node="${n.id}">${icon("chevron-right")}<span>${esc(n.name)}<small>${esc(["Agent", n.team].filter(Boolean).join(" · "))}</small></span></button></td><td>${badge(n.pending || n.revoked ? n.error : n.error ? "离线" : "在线", !n.error)}</td><td>${models}</td><td>${n.error ? "—" : meter(util)}</td><td>${n.error ? "—" : meter(mem, "green")}</td><td>${n.containers.length}</td><td>${btn("toggle", open ? "收起" : "详情", "", "link", `data-node="${n.id}"`)}</td></tr>` +
        `<tr ${open ? "" : "hidden"}><td colspan="7" class="detail">${n.error ? `<div class="error">${esc(n.error)}</div>` : n.gpus.map((g, index) => `<div class="gpu"><b>GPU ${index} · ${model(g)}</b><span>${g.util}% 负载</span><span>${(g.used / 1024).toFixed(1)} / ${g.total / 1024} GB</span><span>${g.temp} °C</span><span>${g.power ?? "—"} W</span>${esc(owner(n, g.id)?.name || "未分配")}</div>`).join("")}<div class="actions">${n.updated ? `<span class="sub">最近上报 ${time(n.updated)}</span>` : ""}${!n.pending && !n.revoked ? btn("revoke", "吊销凭证", "key-round", "danger", `data-node="${n.id}"`) : ""}${btn("remove", n.pending ? "取消注册" : "移除节点", "trash-2", "danger", `data-node="${n.id}"`)}${!n.error && free(n).length ? btn("create", "创建容器", "plus", "", `data-node="${n.id}"`) : ""}</div></td></tr>`
      );
    })
    .join("");
  return `<section class="card"><div class="bar"><h2>节点列表 <em>${nodes().length}</em></h2>${page === "home" ? '<a href="#nodes">查看全部 ' + icon("arrow-right") + "</a>" : ""}</div>${rows ? table(["节点名称", "状态", "GPU 配置", "GPU 利用率", "显存占用", "容器数", "操作"], rows) : empty("暂无节点")}</section>`;
}
function containerPanel() {
  const rows = containers()
    .map((c) => {
      const attr = `data-node="${c.node.id}" data-id="${esc(c.id)}"`,
        run = c.state === "running";
      const n = c.node, gpu = n.gpus.findIndex((g) => g.id === c.gpu);
      const disk = dataDisk(c);
      const system = n.error ? "—" : formatGiB(c.systemUsedBytes);
      const storage = disk && !n.error && disk.totalBytes
        ? `${formatGiB(disk.usedBytes)} / ${diskSize(disk)}`
        : "";
      const holder = owner(n, c.gpu);
      const released = stopped(c) && n.releaseOnStop;
      const blocked = gpu < 0 || (holder && holder.id !== c.id);
      const card = gpu < 0 ? "原显卡离线" : `GPU ${gpu}`;
      const allocation = released
        ? `未分配<small>${card}${holder ? ` · ${esc(holder.name)} 使用中` : gpu >= 0 ? " · 可用" : ""}</small>`
        : card;
      const action = (id, t, disabled = false) =>
        btn(id, t, "", id === "rm" ? "link danger" : "link", attr + (disabled ? " disabled" : ""));
      const address = c.publicPort ? `${esc(data.gateway)}:${c.publicPort}<small>${run && !n.error ? "公网" : "端口保留"}</small>` : "公网已关闭";
      const status = n.error ? "未知" : run ? "运行中" : stopped(c) ? "已关机" : c.state;
      let controls = action("ssh", "SSH");
      if (run) controls += action("restart", "重启") + action("stop", "关机");
      if (stopped(c)) controls += action("start", "开机", blocked);
      if (run || stopped(c) || c.state === "dead") controls += action("rm", "删除");
      return `<tr><td><b>${esc(c.name)}</b><small>${esc(n.name)}</small></td>
        <td>${badge(status, run && !n.error)}</td><td>${n.error ? "—" : allocation}</td>
        <td>${system}</td><td>${esc(disk?.name || "—")}${storage ? `<small>${storage}</small>` : ""}</td><td>${address}</td>
        <td><div class="actions">${n.error ? "—" : controls}</div></td></tr>`;
    })
    .join("");
  return `<section class="card">${rows ? table(["容器 / 节点", "状态", "显卡", "系统盘", "数据盘", "SSH 地址", "操作"], rows) : empty("暂无容器")}</section>`;
}
const maxDiskGiB = 16384;
const diskSize = (disk) => disk.capacityGiB ? `${disk.capacityGiB} GiB` : "未限额";
function formatGiB(bytes) {
  if (bytes == null) return "—";
  const used = bytes / 2 ** 30;
  const text = used > 0 && used < 0.01 ? "< 0.01" : +used.toFixed(2);
  return `${esc(text)} GiB`;
}
function usage(disk) {
  if (!disk.totalBytes) return "—";
  const percent = Math.round(100 * disk.usedBytes / disk.totalBytes);
  return `<div title="文件系统总容量 ${(disk.totalBytes / 2 ** 30).toFixed(2)} GiB">${formatGiB(disk.usedBytes)}
    ${meter(percent, percent > 90 ? "full" : "")}</div>`;
}
function diskPanel() {
  const rows = nodes().flatMap((n) => (n.disks || []).map((d) => {
    const c = attached(n, d.id);
    const attr = `data-node="${n.id}" data-disk="${d.id}"`;
    const status = n.error ? "节点离线" : c ? "已绑定" : "可挂载";
    let controls = "";
    if (!n.error) {
      if (d.capacityGiB) controls += btn("resizeDisk", d.pendingGiB ? "重试扩容" : "扩容", "", "link", attr);
      if (!c && free(n).length) controls += btn("create", "创建容器", "", "link", attr);
      if (!c) controls += btn("deleteDisk", "删除", "", "link danger", attr);
    }
    return `<tr><td><b>${esc(d.name)}</b><small>${esc(n.name)}</small></td>
      <td>${badge(status, !n.error && !c)}</td>
      <td>${diskSize(d)}</td><td>${n.error ? "—" : usage(d)}</td>
      <td>${c ? esc(c.name) : "—"}</td>
      <td><div class="actions">${controls || "—"}</div></td></tr>`;
  })).join("");
  return `<section class="card">${rows ? table(["数据盘 / 节点", "状态", "容量", "已用", "绑定容器", "操作"], rows) : empty("暂无数据盘")}</section>`;
}
const capacityField = (label = "容量") =>
  `<label>${label} (GiB)<input name="capacityGiB" type="number" min="1" step="1" required></label>`;
function setCapacity(input, node, current = 0) {
  const max = Math.min(maxDiskGiB, current + node.availableGiB);
  input.min = current + 1;
  input.max = max;
  input.value = Math.min(max, current ? current * 2 : 50);
}
function diskForm() {
  const candidates = online().filter((n) => n.disks && n.availableGiB > 0);
  if (!candidates.length) return popup("新建数据盘", "<p>暂无可分配空间，请检查节点存储服务。</p>");
  popup("新建数据盘", `
    <label>所属节点<select name="node">${candidates.map((n) => `<option value="${n.id}">${esc(n.name)} · 可分配 ${n.availableGiB} GiB</option>`).join("")}</select></label>
    <label>数据盘名称<input name="name" required maxlength="48" placeholder="training-data"></label>
    ${capacityField()}`, "新建数据盘");
  const form = $("dialog form"), f = form.elements;
  f.node.onchange = () => setCapacity(f.capacityGiB, candidates[f.node.selectedIndex]);
  f.node.onchange();
  form.onsubmit = (e) => {
    e.preventDefault();
    execute({ action: "createDisk", node: f.node.value, name: f.name.value, capacityGiB: f.capacityGiB.valueAsNumber });
  };
}
function resizeForm(node, disk) {
  if (disk.pendingGiB) {
    popup("重试扩容", `<b>${esc(disk.name)} · ${diskSize(disk)} → ${disk.pendingGiB} GiB</b>`, "重试扩容");
    $("dialog form").onsubmit = (e) => {
      e.preventDefault();
      execute({ action: "resizeDisk", node: node.id, disk: disk.id, capacityGiB: disk.pendingGiB });
    };
    return;
  }
  if (!node.availableGiB || disk.capacityGiB >= maxDiskGiB)
    return popup("数据盘扩容", "<p>暂无可扩容空间</p>");
  popup("数据盘扩容", `
    <b>${esc(node.name)} / ${esc(disk.name)}</b>
    <div class="sub">当前 ${diskSize(disk)} · 最多可扩至 ${Math.min(maxDiskGiB, disk.capacityGiB + node.availableGiB)} GiB</div>
    ${capacityField("新容量")}`, "确认扩容");
  const form = $("dialog form"), input = form.elements.capacityGiB;
  setCapacity(input, node, disk.capacityGiB);
  form.onsubmit = (e) => {
    e.preventDefault();
    execute({ action: "resizeDisk", node: node.id, disk: disk.id, capacityGiB: input.valueAsNumber });
  };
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
  popup("添加 GPU 节点", `
    <label>节点名称<input name="name" required maxlength="40" placeholder="gpu-node-02"></label>
    <label>分组（可选）<input name="team" maxlength="40" placeholder="杭州实验室"></label>`, "生成安装命令");
  $("dialog form").onsubmit = (e) => {
    e.preventDefault();
    execute({ action: "invite", ...Object.fromEntries(new FormData(e.target)) });
  };
}
function installation(req, invite) {
  const command = `(set -eu; d=$(mktemp -d); trap 'rm -rf -- "$d"' EXIT; cd "$d"; curl -fsS '${location.origin}/agent/linux-amd64.tar.gz' -o node.tgz; echo '${invite.sha256}  node.tgz' | sha256sum -c -; tar -xzf node.tgz; sudo bash ./install.sh '${location.origin}')`;
  const copy = (id, text) => `<div class="copy"><code id="${id}">${esc(text)}</code>${btn("copy", "复制", "copy", "", `data-value="${id}"`)}</div>`;
  popup("接入 " + esc(req.name), `
    <label>1. 在 GPU 主机执行</label>${copy("install", command)}
    <label>2. 按提示输入注册令牌</label>${copy("token", invite.token)}
    <p class="warning">令牌仅显示一次，${time(invite.expires)} 失效。</p>
    <div id="joining" class="sub">等待节点上线…</div>`);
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
function createForm(node, selectedDisk) {
  const candidates = online().filter((n) => free(n).length);
  if (!candidates.length) {
    popup(
      "创建容器",
      `<p>暂无空闲 GPU</p>${btn("add", "添加节点", "plus", "primary")}`,
    );
    return;
  }
  popup(
    "创建容器",
    `<label>容器名称<input name="name" placeholder="torch-dev" required maxlength="48"></label>
    <label>GPU 节点<select name="node">${candidates.map((n) => `<option value="${n.id}" ${node === n ? "selected" : ""}>${esc(n.name)} · ${free(n).length} 张可用</option>`).join("")}</select></label>
    <label>显卡<select name="gpu" required></select></label>
    <div class="disk-fields">
      <label>数据盘 · /workspace<select name="disk"></select></label>
      <label>数据盘名称<input name="newDisk" maxlength="48" placeholder="默认同容器名"></label>
    </div>
    <div class="disk-fields">
      <label>公网 SSH<select name="access"><option value="public" ${data.sshPorts.free ? "" : "disabled"}>${data.sshPorts.free ? "自动分配端口" : "公网端口已用完"}</option><option value="deferred">暂不开启</option></select></label>
      ${capacityField()}
    </div>
    <div class="sub" id="disk-hint">项目、数据集和训练结果请保存到 /workspace。</div>
    <div class="sub">CUDA 12.4 · 4 核 CPU · 16 GB 内存</div>`,
    "创建容器",
  );
  const form = $("dialog form"),
    f = form.elements;
  function selectNode() {
    const n = candidates.find((n) => n.id === Number(f.node.value));
    const disks = (n.disks || []).filter((d) => !attached(n, d.id));
    const canCreate = n.availableGiB > 0;
    f.disk.innerHTML = (canCreate ? `<option value="new">新建数据盘</option>` : "") +
      `<option value="">不挂载</option>` +
      disks.map((d) => `<option value="${d.id}">${esc(d.name)} · ${diskSize(d)}</option>`).join("");
    if (canCreate) {
      setCapacity(f.capacityGiB, n);
      f.capacityGiB.title = `可分配 ${n.availableGiB} GiB`;
    }
    if (selectedDisk && node === n) f.disk.value = selectedDisk;
    f.disk.onchange = () => {
      const creating = f.disk.value === "new";
      $("#disk-hint").hidden = !f.disk.value;
      for (const field of [f.newDisk, f.capacityGiB]) {
        field.disabled = !creating;
        field.closest("label").hidden = !creating;
      }
    };
    f.disk.onchange();
    f.gpu.innerHTML = free(n)
      .map(
        (g) =>
          `<option value="${esc(g.id)}">GPU ${n.gpus.indexOf(g)} · ${model(g)} · ${+(g.total / 1024).toFixed(1)} GB</option>`,
      )
      .join("");
  }
  selectNode();
  f.node.onchange = selectNode;
  form.onsubmit = (e) => {
    e.preventDefault();
    const { access, disk, newDisk, capacityGiB, ...values } = Object.fromEntries(new FormData(form));
    if (disk === "new") {
      values.newDisk = newDisk || values.name;
      values.capacityGiB = Number(capacityGiB);
    } else if (disk) values.disk = disk;
    execute({ action: "create", ...values, public: access === "public" });
  };
}
function connection(c, password) {
  const cmd = c.publicPort && `ssh -p ${c.publicPort} gpu@${data.gateway}`;
  const attr = `data-node="${c.node.id}" data-id="${esc(c.id)}"`;
  const toggle = c.publicPort
    ? btn("unpublish", "关闭公网 SSH", "", "link danger", attr)
    : btn("publish", "开启公网 SSH", "", "link", attr);
  const row = (title, id, v) =>
    `<label>${title}</label><div class="copy"><code id="${id}">${esc(v)}</code>${btn("copy", "复制", "copy", "", `data-value="${id}"`)}</div>`;
  popup(
    "SSH 登录信息",
    `<b>${esc(c.name)} · ${esc(c.node.name)}</b>
    ${cmd ? row("SSH 命令", "cmd", cmd) : "<span>公网 SSH 已关闭</span>"}
    ${c.disk ? `<div class="copy upload-path">上传目录 <code id="upload-path">/workspace</code>${btn("copy", "复制", "copy", "", 'data-value="upload-path"')}</div>` : ""}
    ${password
      ? row("登录密码", "password", password) + "<p>密码仅显示一次，请保存。</p>"
      : c.state !== "running" ? (cmd ? "<span>开机后可连接</span>" : "")
      : btn("reset", "重置密码", "key-round", "", attr)}
    ${toggle}`,
  );
}
const confirms = {
  publish: ["开启公网 SSH", "开放公网访问，密码不变。"],
  unpublish: ["关闭公网 SSH", "断开 SSH 并释放端口。"],
  revoke: ["吊销节点凭证", "释放全部公网端口，容器继续运行。恢复接入需重新注册。"],
  remove: ["移除节点", "凭证和令牌失效，主机文件及服务保留。"],
  stop: ["关机", "中断训练和 SSH，释放显卡。保留环境、数据和端口。"],
  restart: ["重启容器", "进行中的训练和 SSH 连接将中断。"],
  reset: ["重置密码", "旧密码失效，已有连接不受影响。"],
};
async function execute(req) {
  if (busy) return;
  busy = true;
  document.body.classList.add("busy");
  const submit = $("dialog [type=submit]");
  if ($("#problem")) $("#problem").textContent = "";
  const pending = setTimeout(() => submit?.setAttribute("aria-busy", "true"), 250);
  try {
    const secret = await load(req);
    if (req.action === "invite" && secret) return installation(req, secret);
    if (secret || req.action === "publish" || req.action === "unpublish") {
      const c = containers().find(
        (c) =>
          c.node.id === Number(req.node) &&
          (req.id ? req.id === c.id : c.name === req.name),
      );
      if (!c) throw Error("容器状态发生变化，请刷新后查看");
      connection(c, secret);
    } else {
      if (dialog.open) closeDialog();
      note(req.action === "refresh" ? "数据已刷新" : "操作成功");
    }
  } catch (err) {
    if ($("#problem")) $("#problem").textContent = err.message;
    else note(err.message);
  } finally {
    clearTimeout(pending);
    submit?.removeAttribute("aria-busy");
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
    document.body.classList.toggle(mobile.matches ? "menu" : "collapsed");
  }
  if (act === "refresh") execute({ action: "refresh" });
  if (act === "close") closeDialog();
  if (act === "add") addForm();
  if (act === "create" || act === "allocate") createForm(n, el.dataset.disk);
  if (act === "createDisk") diskForm();
  if (act === "resizeDisk") resizeForm(n, n.disks.find((d) => d.id === el.dataset.disk));
  if (act === "deleteDisk") {
    const disk = n.disks.find((d) => d.id === el.dataset.disk);
    popup("删除数据盘", `<b>${esc(n.name)} / ${esc(disk.name)}</b>
      <p class="warning">盘内所有文件将永久删除。</p>`, "永久删除数据盘", true);
    $("dialog form").onsubmit = (event) => {
      event.preventDefault();
      execute({ action: act, node, disk: disk.id, confirm: disk.name });
    };
  }
  if (act === "range") {
    if (range === Number(value)) return;
    range = Number(value);
    $(".segments .selected").classList.remove("selected");
    el.classList.add("selected");
    drawChart();
  }
  if (act === "toggle") {
    const row = el.closest("tr");
    const open = !expanded.has(n.id);
    if (open) expanded.add(n.id);
    else expanded.delete(n.id);
    row.nextElementSibling.hidden = !open;
    row.querySelector(".link").textContent = open ? "收起" : "详情";
    row.querySelector(".host").setAttribute("aria-expanded", String(open));
  }
  if (act === "help")
    popup(
      "接入指南",
      `<p>在「GPU 节点」添加节点，复制安装命令到 GPU 主机执行，按提示输入注册令牌。</p><p>Linux x86_64 · systemd · NVIDIA 驱动 · Docker · NVIDIA Container Toolkit · Python 3</p>`,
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
        `<div style="overflow-wrap:anywhere">${verb} <b>${target}</b>？</div>
        <p class="warning">${c.disk ? `保留数据盘 ${esc(diskName(c))}，其余文件将永久删除。` : "容器内所有文件将永久删除。"}</p>`,
        "确认删除",
        true,
      );
      req.confirm = c.name;
    } else {
      const [title, msg] = act === "stop" && !n.releaseOnStop
        ? ["关机", "旧版节点关机后仍占用显卡。训练和 SSH 会话将中断。"]
        : confirms[act];
      const label = act === "remove" && n.pending ? "取消注册" : title;
      popup(label, `<b>${target}</b><p class="warning">${msg}</p>`, label, true);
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
mobile.addEventListener("change", () => document.body.classList.remove("menu"));
function sync() {
  if (!busy && !dialog.open)
    load().catch((err) => {
      console.error(err.stack);
      note("无法加载数据，请检查管理端");
    });
}
sync();
setInterval(sync, 15000);
