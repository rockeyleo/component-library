const KINDS = [
  ["package", "封装"],
  ["unit", "单位"],
  ["tolerance", "精度"],
  ["ratings", "耐性"],
];

const $ = (selector) => document.querySelector(selector);

function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[ch]));
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  let body = null;
  try {
    body = await res.json();
  } catch (_) {
    /* 非 JSON 响应 */
  }
  if (!res.ok) {
    throw new Error((body && body.error) || `请求失败（${res.status}）`);
  }
  return body ? body.data : null;
}

function toast(message, type = "info") {
  const el = $("#toast");
  el.textContent = message;
  el.className = `toast show ${type}`;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => {
    el.className = "toast";
  }, 2400);
}

function chip(kind, value, parent = "", extraClass = "") {
  return `<span class="option-chip ${extraClass}">${esc(value)}<button type="button" class="option-del" data-kind="${kind}" data-value="${esc(value)}"${
    parent ? ` data-parent="${esc(parent)}"` : ""
  } title="删除">×</button></span>`;
}

function renderCategory(data) {
  const majors = data.category || [];
  const subMap = data.subcategory || {};
  const majorsHtml = majors.length
    ? majors
        .map((major) => {
          const children = subMap[major] || [];
          const childChips = children.length
            ? children.map((child) => chip("subcategory", child, major, "sub-chip")).join("")
            : '<span class="muted">暂无小类</span>';
          return `<div class="option-major">
            <div class="option-major-head">${chip("category", major)}</div>
            <div class="option-chips option-subchips">${childChips}</div>
            <form class="option-add" data-kind="subcategory" data-parent="${esc(major)}">
              <input class="input" name="value" maxlength="64" placeholder="在「${esc(major)}」下新增小类…" autocomplete="off">
              <button class="btn ghost sm" type="submit">添加小类</button>
            </form>
          </div>`;
        })
        .join("")
    : '<span class="muted">暂无大类</span>';
  return `<div class="option-group">
      <h3>大类 / 小类<span class="muted">（${majors.length} 个大类）</span></h3>
      <form class="option-add" data-kind="category">
        <input class="input" name="value" maxlength="64" placeholder="新增大类…" autocomplete="off">
        <button class="btn ghost sm" type="submit">添加大类</button>
      </form>
      <div class="option-majors">${majorsHtml}</div>
    </div>`;
}

function render(data) {
  const box = $("#option-groups");
  box.innerHTML = [
    renderCategory(data),
    ...KINDS.map(([kind, label]) => {
      const values = data[kind] || [];
      const chips = values.length
        ? values.map((value) => chip(kind, value)).join("")
        : '<span class="muted">暂无选项</span>';
      return `<div class="option-group">
          <h3>${label}<span class="muted">（${values.length}）</span></h3>
          <div class="option-chips">${chips}</div>
          <form class="option-add" data-kind="${kind}">
            <input class="input" name="value" maxlength="64" placeholder="新增${label}…" autocomplete="off">
            <button class="btn ghost sm" type="submit">添加</button>
          </form>
        </div>`;
    }),
  ].join("");
}

async function load() {
  try {
    render(await api("/api/options"));
  } catch (err) {
    toast(err.message, "error");
  }
}

async function addOption(kind, value, parent = "") {
  try {
    render(
      await api("/api/options", {
        method: "POST",
        body: JSON.stringify({ kind, value, parent }),
      })
    );
    toast("已添加", "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

async function deleteOption(kind, value, parent = "") {
  const label =
    kind === "subcategory"
      ? `删除小类「${parent} / ${value}」？已使用该值的元件不会被修改。`
      : kind === "category"
        ? `删除大类「${value}」？其下所有小类会一并删除，已使用该值的元件不会被修改。`
        : `删除选项「${value}」？已使用该值的元件不会被修改。`;
  if (!confirm(label)) return;
  try {
    render(
      await api("/api/options", {
        method: "DELETE",
        body: JSON.stringify({ kind, value, parent }),
      })
    );
    toast("已删除", "success");
  } catch (err) {
    toast(err.message, "error");
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("#option-groups").addEventListener("submit", (event) => {
    const form = event.target.closest("form.option-add");
    if (!form) return;
    event.preventDefault();
    const input = form.elements.value;
    const value = input.value.trim();
    if (!value) {
      toast("请输入内容", "error");
      return;
    }
    addOption(form.dataset.kind, value, form.dataset.parent || "").then(() => {
      input.value = "";
    });
  });

  $("#option-groups").addEventListener("click", (event) => {
    const button = event.target.closest(".option-del");
    if (!button) return;
    deleteOption(button.dataset.kind, button.dataset.value, button.dataset.parent || "");
  });

  load();
});
