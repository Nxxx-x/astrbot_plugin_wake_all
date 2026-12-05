const listEl = document.getElementById("list");
const statusEl = document.getElementById("status");
const searchEl = document.getElementById("search");
const saveBtn = document.getElementById("save");

const state = { items: [], selected: new Set(), active: false };

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** 宿主会注入 bridge，但注入时机可能晚于本脚本，轮询等待。 */
async function waitBridge(timeout = 5000) {
  const start = Date.now();
  while (Date.now() - start < timeout) {
    const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
    if (bridge) return bridge;
    await sleep(80);
  }
  return null;
}

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.className = "status" + (kind ? " " + kind : "");
}

function showEmpty(text) {
  listEl.innerHTML = "";
  const div = document.createElement("div");
  div.className = "empty";
  div.textContent = text;
  listEl.appendChild(div);
}

function matches(item, keyword) {
  if (!keyword) return true;
  return (item.display_name + " " + item.name).toLowerCase().includes(keyword);
}

function render() {
  const keyword = (searchEl.value || "").trim().toLowerCase();

  if (!state.items.length) {
    showEmpty("没有读到插件，可能这个 AstrBot 版本不支持插件页面");
    return;
  }

  const shown = state.items.filter((item) => matches(item, keyword));
  if (!shown.length) {
    showEmpty("没有匹配的插件");
    return;
  }

  const frag = document.createDocumentFragment();
  shown.forEach((item) => {
    const row = document.createElement("label");
    row.className = "row";

    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = state.selected.has(item.name);
    box.addEventListener("change", () => {
      if (box.checked) state.selected.add(item.name);
      else state.selected.delete(item.name);
      updateStatus();
    });

    const name = document.createElement("span");
    name.className = "name";
    name.textContent = item.display_name;
    if (item.display_name !== item.name) name.title = item.name;

    const meta = document.createElement("span");
    meta.className = "meta" + (item.commands ? "" : " none");
    meta.textContent = item.commands ? item.commands + " 条指令" : "无指令";

    row.append(box, name, meta);
    frag.appendChild(row);
  });

  listEl.innerHTML = "";
  listEl.appendChild(frag);
  updateStatus();
}

function updateStatus() {
  if (!state.selected.size) {
    setStatus("未勾选，插件不生效");
  } else {
    setStatus("已选 " + state.selected.size + " 个插件");
  }
}

async function main() {
  const bridge = await waitBridge();
  if (!bridge) {
    showEmpty(
      "没有拿到 AstrBot 的页面接口。请从插件详情页的「唤醒设置」进入，不要直接打开 HTML 文件。"
    );
    setStatus("无法连接", "err");
    return;
  }

  if (typeof bridge.apiGet !== "function") {
    showEmpty("当前 AstrBot 的页面接口版本过低，请升级到 4.24.2 以上。");
    setStatus("版本不支持", "err");
    return;
  }

  try {
    await Promise.race([bridge.ready(), sleep(4000)]);
  } catch (err) {
    console.warn("[wake_all] bridge.ready 失败", err);
  }

  try {
    const data = await bridge.apiGet("plugins");
    state.items = (data && data.plugins) || [];
    state.selected = new Set((data && data.selected) || []);
    state.active = Boolean(data && data.active);
    render();
    if (!state.selected.size) setStatus("未勾选，插件不生效");
  } catch (err) {
    showEmpty("读取插件列表失败：" + (err && err.message ? err.message : err));
    setStatus("读取失败", "err");
    return;
  }

  searchEl.addEventListener("input", render);

  saveBtn.addEventListener("click", async () => {
    saveBtn.disabled = true;
    setStatus("保存中…");
    const list = Array.from(state.selected);
    try {
      const res = await bridge.apiPost("selection", { plugins: list });
      if (!list.length) {
        setStatus("已保存，插件不生效", "ok");
      } else if (!res || !res.active) {
        setStatus("已保存，勾选的插件还没有可放行的指令", "err");
      } else {
        const scope = (res && res.scope) || [];
        setStatus("已保存，放行 " + scope.length + " 条指令", "ok");
      }
    } catch (err) {
      setStatus("保存失败：" + (err && err.message ? err.message : err), "err");
    }
    saveBtn.disabled = false;
  });
}

main();
