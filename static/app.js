const state = {
  page: 1,
  pageSize: 20,
  total: 0,
  q: "",
  filterField: "",
  filterValue: "",
  rows: [],
  editing: null,
  selected: new Set(),
  sort: "",
  order: "asc",
  options: {},
  seq: 0,
  version: 0,
};

const STATUS_LABELS = { registered: "待入库", stored: "已入库" };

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
  }, 2800);
}

function openOverlay(id) {
  $(id).classList.remove("hidden");
}

function closeOverlays() {
  document.querySelectorAll(".overlay").forEach((el) => el.classList.add("hidden"));
}

/* ---------- 数据加载 ---------- */

async function loadStats() {
  const data = await api("/api/stats");
  $("#stat-total").textContent = data.total;
  $("#stat-stored").textContent = data.stored;
  $("#stat-registered").textContent = data.registered;
  $("#stat-zero").textContent = data.zero_stock;
  $("#foot-version").textContent = `v${data.version}`;
  $("#foot-time").textContent = data.updated_at || "-";
  state.version = Number(data.version) || 0;
}

async function loadOptions() {
  const data = await api("/api/options");
  state.options = data || {};
  populateFormSelects();
  populateFilterValues();
}

const SELECT_FIELDS = ["category", "package", "unit", "tolerance", "ratings"];

function fillFormSelect(select) {
  const kind = select.dataset.options;
  if (kind === "subcategory") return;
  const values = state.options[kind] || [];
  const current = select.value;
  select.innerHTML =
    '<option value="">（未填）</option>' +
    values.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
  if (current) ensureSelectValue(select, current);
  else select.value = "";
}

function refreshSubcategories(preselect) {
  const form = $("#form");
  const select = form.elements.subcategory;
  if (!select) return;
  const major = form.elements.category.value;
  const children = (state.options.subcategory || {})[major] || [];
  const current = preselect === undefined ? select.value : String(preselect ?? "");
  select.innerHTML =
    '<option value="">（不填）</option>' +
    children.map((value) => `<option value="${esc(value)}">${esc(value)}</option>`).join("");
  select.disabled = !major;
  ensureSelectValue(select, current);
}

function populateFormSelects() {
  document.querySelectorAll("#form select[data-options]").forEach(fillFormSelect);
  refreshSubcategories();
}

function ensureSelectValue(select, value) {
  const text = String(value ?? "");
  if (text && ![...select.options].some((option) => option.value === text)) {
    select.insertAdjacentHTML("beforeend", `<option value="${esc(text)}">${esc(text)}</option>`);
  }
  select.value = text;
}

const FILTER_FIELDS = [
  "category", "subcategory", "package", "unit",
  "tolerance", "ratings", "status", "quantity",
];

function filterValueOptions(field) {
  if (field === "status") {
    return [["registered", "待入库"], ["stored", "已入库"]];
  }
  if (field === "subcategory") {
    const seen = new Map();
    Object.entries(state.options.subcategory || {}).forEach(([parent, children]) => {
      children.forEach((child) => {
        if (!seen.has(child)) seen.set(child, `${parent} / ${child}`);
      });
    });
    return [...seen.entries()];
  }
  return (state.options[field] || []).map((value) => [value, value]);
}

function applyFieldFilter(field, value) {
  if (!field || !value) return;
  if (state.filterField === field && state.filterValue === String(value)) {
    clearFieldFilter();
    return;
  }
  state.filterField = field;
  state.filterValue = String(value);
  syncDuplicateFieldOption(field);
  const fieldSelect = $("#filter-field");
  if (fieldSelect) fieldSelect.value = field;
  populateFilterValues();
  state.page = 1;
  loadList().catch((err) => toast(err.message, "error"));
}

function clearFieldFilter() {
  state.filterField = "";
  state.filterValue = "";
  syncDuplicateFieldOption("");
  const fieldSelect = $("#filter-field");
  if (fieldSelect) fieldSelect.value = "";
  populateFilterValues();
  state.page = 1;
  loadList().catch((err) => toast(err.message, "error"));
}

function syncDuplicateFieldOption(field) {
  const select = $("#filter-field");
  if (!select) return;
  let option = select.querySelector('option[value="duplicate"]');
  if (field === "duplicate") {
    if (!option) {
      option = document.createElement("option");
      option.value = "duplicate";
      option.textContent = "疑似重复";
      select.appendChild(option);
    }
  } else if (option) {
    option.remove();
  }
}

function updateFilterClear() {
  const button = $("#filter-clear");
  if (!button) return;
  button.classList.toggle("hidden", !(state.filterField && state.filterValue !== ""));
}

function populateFilterValues() {
  const field = state.filterField;
  const valueSelect = $("#filter-value");
  const numberInput = $("#filter-number");
  if (!valueSelect || !numberInput) return;
  updateFilterClear();
  if (field === "duplicate") {
    valueSelect.classList.add("hidden");
    numberInput.classList.add("hidden");
    return;
  }
  if (!field || !FILTER_FIELDS.includes(field)) {
    valueSelect.classList.add("hidden");
    numberInput.classList.add("hidden");
    return;
  }
  if (field === "quantity") {
    valueSelect.classList.add("hidden");
    numberInput.classList.remove("hidden");
    numberInput.value = state.filterValue;
    return;
  }
  numberInput.classList.add("hidden");
  valueSelect.innerHTML =
    '<option value="">全部</option>' +
    filterValueOptions(field)
      .map(([value, label]) => `<option value="${esc(value)}">${esc(label)}</option>`)
      .join("");
  valueSelect.classList.remove("hidden");
  ensureSelectValue(valueSelect, state.filterValue);
}

async function loadList() {
  const seq = ++state.seq;
  const params = new URLSearchParams({
    q: state.q,
    page: state.page,
    page_size: state.pageSize,
  });
  if (state.sort) {
    params.set("sort", state.sort);
    params.set("order", state.order);
  }
  if (state.filterField && state.filterValue !== "") {
    params.set("field", state.filterField);
    params.set("value", state.filterValue);
  }
  const data = await api(`/api/components?${params.toString()}`);
  if (seq !== state.seq) return;
  state.rows = data.items;
  state.total = data.total;
  const ids = new Set(data.items.map((row) => Number(row.id)));
  state.selected = new Set([...state.selected].filter((id) => ids.has(id)));
  renderTable();
  renderPager();
  renderSortIndicator();
  updateBulkBar();
}

function formatUpdated(value) {
  const text = String(value ?? "");
  const match = text.match(/^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/);
  if (!match) return text;
  return `${match[1].slice(2)}/${match[2]}/${match[3]} ${match[4]}:${match[5]}`;
}

function renderTable() {
  const tbody = $("#tbody");
  const empty = $("#empty");
  const table = $("#table");

  if (!state.rows.length) {
    tbody.innerHTML = "";
    table.classList.add("hidden");
    empty.classList.remove("hidden");
    empty.querySelector(".empty-title").textContent =
      state.q || state.filterField ? "没有匹配的元件" : "暂无元件";
    empty.querySelector(".muted").textContent =
      state.q || state.filterField
        ? "试试更换关键词或筛选条件"
        : "点击右上角「导入 CSV」或「拍照录入」，也可以通过「新增元件」添加第一条记录";
    return;
  }

  table.classList.remove("hidden");
  empty.classList.add("hidden");
  tbody.innerHTML = state.rows
    .map((row) => {
      const isRegistered = row.status === "registered";
      const quantity = row.quantity === null || row.quantity === undefined
        ? '<span class="muted">—</span>'
        : String(row.quantity);
      const location = isRegistered
        ? '<span class="muted">待分配</span>'
        : row.location
          ? esc(row.location)
          : '<span class="muted">—</span>';
      const imageAction = row.image
        ? `<button type="button" class="link" data-act="image" data-id="${row.id}">原图</button>`
        : "";
      const unreviewed = Number(row.reviewed) === 0;
      const checked = state.selected.has(Number(row.id));
      const mergePartner = row.merge_target || row.merge_partner;
      const mergeText = mergePartner
        ? [mergePartner.name, mergePartner.package, mergePartner.value + (mergePartner.unit || "")]
            .filter(Boolean)
            .join(" / ")
        : "";
      const duplicateActive =
        state.filterField === "duplicate" && Number(state.filterValue) === Number(row.id);
      const mergeBadge = mergePartner
        ? `<button type="button" class="tag merge-tag tag-btn${duplicateActive ? " active" : ""}" data-filter-kind="duplicate" data-filter-value="${row.id}" title="只看与「${esc(mergeText)}」重复的条目（再点一次取消）">疑似重复</button>`
        : "";
      const jlc = row.jlc_part_no && row.jlc_part_no !== row.part_no
        ? `<div class="sub muted mono">${esc(row.jlc_part_no)}</div>`
        : "";
      const valueText = [row.value, row.unit].filter(Boolean).join("");
      const specText = [valueText, row.tolerance].filter(Boolean).join(" ");
      const spec = specText ? `<div class="sub muted">${esc(specText)}</div>` : "";
      const confirmAction = unreviewed
        ? `<button type="button" class="link" data-act="confirm" data-id="${row.id}">确认</button>`
        : "";
      const mergeAction = mergePartner
        ? `<button type="button" class="link merge" data-act="merge" data-id="${row.id}">合并</button>
           <button type="button" class="link ignore" data-act="ignore" data-id="${row.id}">忽略</button>`
        : "";
      const categoryActive =
        state.filterField === "category" && state.filterValue === row.category;
      const subcategoryActive =
        state.filterField === "subcategory" && state.filterValue === row.subcategory;
      return `
      <tr class="${unreviewed ? "unreviewed" : ""}${mergePartner ? " merge-candidate" : ""}" data-id="${row.id}"${unreviewed ? ' title="识别结果未确认，核对后点「确认」"' : ""}>
        <td class="check"><input type="checkbox" class="row-check" data-id="${row.id}"${checked ? " checked" : ""} aria-label="选择 ${esc(row.name)}"></td>
        <td class="mono">${row.part_no ? esc(row.part_no) : '<span class="muted">—</span>'}${jlc}</td>
        <td class="strong">${esc(row.name)}${unreviewed ? ' <span class="tag unreviewed-tag">未确认</span>' : ""}${mergeBadge}${spec}</td>
        <td>${row.category ? `<button type="button" class="tag tag-btn${categoryActive ? " active" : ""}" data-filter-kind="category" data-filter-value="${esc(row.category)}" title="按大类筛选（再点一次取消）">${esc(row.category)}</button>${row.subcategory ? ` <button type="button" class="tag sub-tag tag-btn${subcategoryActive ? " active" : ""}" data-filter-kind="subcategory" data-filter-value="${esc(row.subcategory)}" title="按小类筛选（再点一次取消）">${esc(row.subcategory)}</button>` : ""}` : '<span class="muted">—</span>'}</td>
        <td class="mono">${row.package ? esc(row.package) : '<span class="muted">—</span>'}</td>
        <td class="mono">${valueText ? esc(valueText) : ""}</td>
        <td>${row.tolerance ? esc(row.tolerance) : ""}</td>
        <td class="ratings">${row.ratings ? esc(row.ratings) : ""}</td>
        <td class="num${row.quantity === 0 ? " zero" : ""}">${quantity}</td>
        <td><span class="badge ${isRegistered ? "registered" : "stored"}">${STATUS_LABELS[row.status] || esc(row.status)}</span></td>
        <td class="loc">${location}</td>
        <td class="muted nowrap time">${formatUpdated(row.updated_at)}</td>
        <td class="actions">
          ${confirmAction}
          ${mergeAction}
          ${imageAction}
          <button type="button" class="link" data-act="edit" data-id="${row.id}">编辑</button>
          <button type="button" class="link danger" data-act="delete" data-id="${row.id}">删除</button>
        </td>
      </tr>`;
    })
    .join("");
}

function renderPager() {
  const totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
  $("#page-info").textContent = `共 ${state.total} 条 · 第 ${state.page} / ${totalPages} 页`;
  $("#prev").disabled = state.page <= 1;
  $("#next").disabled = state.page >= totalPages;
}

function renderSortIndicator() {
  document.querySelectorAll("#table th.sortable").forEach((th) => {
    const arrow = th.querySelector(".sort-arrow");
    if (!arrow) return;
    arrow.textContent =
      th.dataset.sort === state.sort ? (state.order === "asc" ? " ↑" : " ↓") : "";
  });
}

function updateBulkBar() {
  const count = state.selected.size;
  $("#bulk-bar").classList.toggle("hidden", count === 0);
  $("#bulk-count").textContent = `已选 ${count} 项`;
  const allChecked =
    state.rows.length > 0 &&
    state.rows.every((row) => state.selected.has(Number(row.id)));
  const allBox = $("#check-all");
  allBox.checked = allChecked;
  allBox.indeterminate = count > 0 && !allChecked;
}

function selectedIds() {
  return [...state.selected];
}

async function confirmRows(ids) {
  if (!ids.length) return;
  const data = await api("/api/components/bulk-review", {
    method: "POST",
    body: JSON.stringify({ ids }),
  });
  toast(`已确认 ${data.updated} 条`, "success");
}

async function bulkConfirm() {
  const ids = selectedIds();
  if (!ids.length) return;
  if (!confirm(`确认选中的 ${ids.length} 条记录？`)) return;
  try {
    await confirmRows(ids);
    state.selected.clear();
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

const MERGE_FIELD_LABELS = {
  name: "名称",
  brand: "品牌",
  source: "来源",
  category: "大类",
  subcategory: "小类",
  package: "封装",
  value: "值",
  unit: "单位",
  tolerance: "精度",
  ratings: "耐性",
  parameters: "参数",
  jlc_part_no: "嘉立创编号",
  part_no: "料号",
  note: "备注",
};

const mergeState = { records: [] };

function recordLabel(row) {
  const valueText = [row.value, row.unit].filter(Boolean).join("");
  return [row.name, row.package, valueText, row.tolerance].filter(Boolean).join(" / ");
}

function recordScore(row) {
  return Object.keys(MERGE_FIELD_LABELS).reduce(
    (sum, field) => sum + String(row[field] ?? "").trim().length,
    0
  );
}

function mergeTargetRecord() {
  return mergeState.records[0] || null;
}

function mergeSourceRecords() {
  return mergeState.records.slice(1);
}

async function fetchComponents(ids) {
  const unique = [...new Set(ids.map(Number))];
  return Promise.all(unique.map((id) => api(`/api/components/${id}`)));
}

async function openMergeModal(ids) {
  const unique = [...new Set(ids.map(Number))];
  if (unique.length < 2) {
    toast("请至少选择两条记录再合并", "error");
    return;
  }
  try {
    const records = await fetchComponents(unique);
    // 信息最多（最长）的排前面，作为合并后的主记录
    records.sort((a, b) => recordScore(b) - recordScore(a) || Number(b.id) - Number(a.id));
    mergeState.records = records;
    renderMergeModal();
    openOverlay("#merge-modal");
  } catch (err) {
    toast(err.message, "error");
  }
}

function renderMergeField(field, label, values, selectedValue) {
  // 较长的值排前面
  const ordered = [...values].sort((a, b) => b.length - a.length);
  const options = ordered
    .map(
      (value) =>
        `<option value="${esc(value)}"${value === selectedValue ? " selected" : ""}>${esc(value)}</option>`
    )
    .join("");
  return `<div class="merge-field" data-field="${field}">
      <span class="merge-field-label">${esc(label)}</span>
      <select class="input merge-select" data-field="${field}">${options}<option value="__custom__">自定义…</option></select>
      <input class="input merge-custom hidden" data-field="${field}" placeholder="输入新的${esc(label)}">
    </div>`;
}

function renderMergeModal() {
  const records = mergeState.records;
  const target = mergeTargetRecord();
  const sources = mergeSourceRecords();
  if (!target || !sources.length) return;

  $("#merge-intro").textContent =
    `将把以下 ${records.length} 条记录合并为一条。数量默认相加，差异字段请选择保留哪个值，或自定义。`;

  const rowHtml = (row) => `
    <div class="merge-row">
      <strong>${esc(row.name)}</strong>
      <span class="muted">${esc(recordLabel(row))}</span>
      <span class="muted">库存 ${row.quantity === null || row.quantity === undefined ? "空" : row.quantity}</span>
    </div>`;
  $("#merge-target").innerHTML = records.map(rowHtml).join("");

  const blocks = [];
  for (const [field, label] of Object.entries(MERGE_FIELD_LABELS)) {
    const values = [];
    const push = (value) => {
      const text = String(value ?? "").trim();
      if (text && !values.includes(text)) values.push(text);
    };
    records.forEach((row) => push(row[field]));
    if (values.length < 2) continue;
    const targetValue = String(target[field] ?? "").trim();
    const selected = targetValue && values.includes(targetValue) ? targetValue : values[0];
    blocks.push(renderMergeField(field, label, values, selected));
  }

  const targetQty = target.quantity === null || target.quantity === undefined ? null : Number(target.quantity);
  const sumQty = records.reduce(
    (acc, row) => acc + (row.quantity === null || row.quantity === undefined ? 0 : Number(row.quantity)),
    0
  );
  if (records.some((row) => row.quantity !== null && row.quantity !== undefined)) {
    blocks.push(`<div class="merge-field" data-field="quantity">
        <span class="merge-field-label">库存</span>
        <select class="input merge-select" data-field="quantity">
          <option value="__sum__" selected>合计：${sumQty}</option>
          <option value="__target__">取第一条：${targetQty === null ? "空" : targetQty}</option>
          <option value="__custom__">自定义…</option>
        </select>
        <input class="input merge-custom hidden" data-field="quantity" type="number" min="0" step="1" placeholder="输入库存数量">
      </div>`);
  }

  $("#merge-fields").innerHTML = blocks.length
    ? blocks.join("")
    : '<p class="muted">没有需要选择的差异字段，直接确认合并即可。</p>';
  $("#merge-note").textContent = "";
}

async function confirmMerge() {
  const target = mergeTargetRecord();
  const sources = mergeSourceRecords();
  if (!target || !sources.length) return;
  const fields = {};
  document.querySelectorAll("#merge-fields .merge-field").forEach((el) => {
    const field = el.dataset.field;
    const select = el.querySelector("select.merge-select");
    const custom = el.querySelector("input.merge-custom");
    let value;
    if (select.value === "__sum__") return;
    if (select.value === "__custom__") {
      const text = custom.value.trim();
      if (text === "") {
        if (field === "quantity") return;
        toast(`请填写${MERGE_FIELD_LABELS[field] || field}`, "error");
        value = "";
      } else {
        value = field === "quantity" ? Number(text) : text;
      }
    } else if (select.value === "__target__") {
      value = target.quantity;
    } else {
      value = select.value;
    }
    fields[field] = value;
  });
  if (fields.name !== undefined && !fields.name) {
    toast("名称不能为空", "error");
    return;
  }
  const button = $("#merge-confirm");
  button.disabled = true;
  button.textContent = "合并中…";
  try {
    await api("/api/components/merge", {
      method: "POST",
      body: JSON.stringify({
        target_id: Number(target.id),
        source_ids: sources.map((row) => Number(row.id)),
        fields,
      }),
    });
    closeOverlays();
    state.selected.clear();
    toast(`已合并 ${sources.length} 条到「${target.name}」`, "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "确认合并";
  }
}

function mergeRow(row) {
  const partner = row.merge_target || row.merge_partner;
  if (!partner) {
    toast("请勾选两条及以上记录后使用「合并」", "error");
    return;
  }
  openMergeModal([Number(row.id), Number(partner.id)]);
}

async function ignoreMerge(row) {
  const partner = row.merge_target || row.merge_partner;
  if (!partner) return;
  if (!confirm(`忽略「${row.name}」与「${partner.name}」的重复提示？两条记录都会保留。`)) return;
  try {
    await api("/api/components/ignore-merge", {
      method: "POST",
      body: JSON.stringify({ ids: [Number(row.id), Number(partner.id)] }),
    });
    toast("已忽略重复提示", "success");
    await loadList();
  } catch (err) {
    toast(err.message, "error");
  }
}

function bulkMerge() {
  const ids = selectedIds();
  if (ids.length < 2) {
    toast("请至少选择两条记录", "error");
    return;
  }
  openMergeModal(ids);
}

async function bulkDelete() {
  const ids = selectedIds();
  if (!ids.length) return;
  if (!confirm(`确定删除选中的 ${ids.length} 条记录？原图也会在无引用时删除。`)) return;
  try {
    const data = await api("/api/components/bulk-delete", {
      method: "POST",
      body: JSON.stringify({ ids }),
    });
    toast(`已删除 ${data.deleted} 条`, "success");
    state.selected.clear();
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

async function refreshAll() {
  await Promise.all([loadStats(), loadOptions(), loadList()]);
}

/* ---------- 新增 / 编辑 ---------- */

const FORM_FIELDS = [
  "part_no", "name", "brand", "source", "category", "subcategory", "package",
  "jlc_part_no", "value", "unit", "tolerance", "ratings",
  "parameters", "quantity", "location", "status",
];

function syncLocationState() {
  const form = $("#form");
  const registered = form.elements.status.value === "registered";
  form.elements.location.disabled = registered;
  if (registered) form.elements.location.value = "";
  $("#location-hint").classList.toggle("hidden", !registered);
}

async function markReviewed(row) {
  if (Number(row.reviewed) !== 0) return;
  try {
    await api(`/api/components/${row.id}/review`, { method: "POST" });
    row.reviewed = 1;
    await loadList();
  } catch (err) {
    toast(err.message, "error");
  }
}

function openEditor(row) {
  state.editing = row || null;
  const form = $("#form");
  form.reset();
  $("#modal-title").textContent = row ? "编辑元件" : "新增元件";
  if (row) {
    FORM_FIELDS.forEach((field) => {
      if (field === "subcategory") return;
      form.elements[field].value = row[field] ?? "";
    });
    // 参数与备注合并为一个输入框，统一存入参数
    form.elements.parameters.value = [row.parameters, row.note]
      .filter(Boolean)
      .join("；");
    SELECT_FIELDS.forEach((field) => ensureSelectValue(form.elements[field], row[field] ?? ""));
    refreshSubcategories(row.subcategory ?? "");
  } else {
    form.elements.quantity.value = 0;
    form.elements.status.value = "registered";
    SELECT_FIELDS.forEach((field) => ensureSelectValue(form.elements[field], ""));
    refreshSubcategories("");
  }
  syncLocationState();
  openOverlay("#modal");
  form.elements.part_no.focus();
}

async function submitForm(event) {
  event.preventDefault();
  const form = $("#form");
  const isEdit = Boolean(state.editing);
  const payload = {};
  FORM_FIELDS.forEach((field) => {
    payload[field] = form.elements[field].value;
  });
  payload.quantity = payload.quantity === "" ? null : Number(payload.quantity);

  const button = $("#btn-save");
  button.disabled = true;
  button.textContent = "保存中…";
  try {
    if (isEdit) {
      await api(`/api/components/${state.editing.id}`, { method: "PUT", body: JSON.stringify(payload) });
    } else {
      await api("/api/components", { method: "POST", body: JSON.stringify(payload) });
    }
    closeOverlays();
    toast(isEdit ? "已更新元件" : "已新增元件", "success");
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  } finally {
    button.disabled = false;
    button.textContent = "保存";
  }
}

async function deleteRow(row) {
  if (!window.confirm(`确定删除「${row.name}」（${row.part_no}）吗？`)) return;
  try {
    await api(`/api/components/${row.id}`, { method: "DELETE" });
    toast("已删除元件", "success");
    if (state.rows.length === 1 && state.page > 1) state.page -= 1;
    await refreshAll();
  } catch (err) {
    toast(err.message, "error");
  }
}

function imageUrl(name) {
  return "/api/images/" + encodeURIComponent(name);
}

function openImage(row) {
  $("#image-title").textContent = `${row.name}（${row.part_no}）`;
  $("#image-meta").textContent = "拍摄原图，供人工核验";
  $("#image-full").src = imageUrl(row.image);
  openOverlay("#image-modal");
}

function closeImageModal() {
  $("#image-modal").classList.add("hidden");
  $("#image-full").removeAttribute("src");
}

/* ---------- CSV 导入 ---------- */

async function importFile(file) {
  const box = $("#import-result");
  box.textContent = "导入中…";
  try {
    const text = await file.text();
    const data = await api("/api/import", {
      method: "POST",
      body: JSON.stringify({ csv: text }),
    });
    box.innerHTML =
      `<div class="ok">导入完成：新增 ${data.created}，更新 ${data.updated}，跳过 ${data.skipped}</div>` +
      (data.errors.length ? `<pre class="err">${esc(data.errors.join("\n"))}</pre>` : "");
    toast(`导入完成：新增 ${data.created}，更新 ${data.updated}`, "success");
    state.page = 1;
    await refreshAll();
  } catch (err) {
    box.innerHTML = `<div class="err">${esc(err.message)}</div>`;
    toast(err.message, "error");
  }
}

/* ---------- 拍照录入 ---------- */

const photoState = { enabled: false, images: [], model: "" };
const PHOTO_LIMIT = 8;

/* 后台识别常驻进度 */
const aiPending = new Set();
let aiCreated = 0;

function showAiProgress(text) {
  $("#ai-progress-text").textContent = text;
  $("#ai-progress").classList.remove("hidden");
}

function updateAiProgress() {
  if (!aiPending.size) return;
  showAiProgress(`AI 识别中 · 剩 ${aiPending.size} 张`);
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("读取图片失败"));
    reader.readAsDataURL(file);
  });
}

async function prepareImage(file) {
  const dataUrl = await readFileAsDataUrl(file);
  const supported = ["image/jpeg", "image/png", "image/webp"].includes(file.type);
  if (supported && file.size <= 1.5 * 1024 * 1024) return dataUrl;
  return new Promise((resolve) => {
    const image = new Image();
    image.onload = () => {
      const maxDim = 2400;
      const scale = Math.min(1, maxDim / Math.max(image.width, image.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(image.width * scale);
      canvas.height = Math.round(image.height * scale);
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      resolve(canvas.toDataURL("image/jpeg", 0.9));
    };
    image.onerror = () => resolve(dataUrl);
    image.src = dataUrl;
  });
}

function resetPhotoModal() {
  photoState.images = [];
  photoState.enabled = false;
  photoState.model = "";
  $("#photo-file").value = "";
  $("#photo-name").textContent = "支持 JPG / PNG / WEBP，可多选";
  $("#photo-thumbs").classList.add("hidden");
  $("#photo-thumbs").innerHTML = "";
  $("#photo-hint").value = "";
  $("#btn-recognize").disabled = true;
  $("#btn-recognize").textContent = "提交后台识别";
  $("#ai-status-text").textContent = "";
  $("#ai-notice").classList.add("hidden");
}

function renderPhotoThumbs() {
  const box = $("#photo-thumbs");
  const count = photoState.images.length;
  if (!count) {
    box.classList.add("hidden");
    box.innerHTML = "";
    $("#photo-name").textContent = "支持 JPG / PNG / WEBP，可多选";
    $("#btn-recognize").disabled = true;
    return;
  }
  box.classList.remove("hidden");
  box.innerHTML = photoState.images
    .map(
      (image, index) =>
        `<div class="photo-thumb">
           <img src="${image.dataUrl}" data-index="${index}" alt="${esc(image.name)}" title="点击查看原图">
           <button type="button" class="photo-thumb-del" data-del="${index}" aria-label="移除这张图片" title="移除">×</button>
         </div>`
    )
    .join("");
  $("#photo-name").textContent = `已选择 ${count} 张`;
  $("#btn-recognize").disabled = !photoState.enabled;
}

async function openPhotoModal() {
  resetPhotoModal();
  openOverlay("#photo-modal");
  try {
    const info = await api("/api/ai/status");
    photoState.enabled = Boolean(info.enabled);
    photoState.model = info.model || "";
    if (info.enabled) {
      $("#ai-status-text").textContent = `模型：${photoState.model}`;
      $("#btn-recognize").disabled = !photoState.images.length;
    } else {
      $("#ai-notice").innerHTML =
        '服务端未配置视觉模型，拍照录入暂不可用。启动服务时添加参数：<br>' +
        '<code>--ai-base-url http://127.0.0.1:11434/v1 --ai-model qwen2.5vl:7b</code>';
      $("#ai-notice").classList.remove("hidden");
    }
  } catch (err) {
    toast(err.message, "error");
  }
}

async function handlePhotoFiles(files) {
  const selected = Array.from(files).slice(0, PHOTO_LIMIT);
  if (files.length > PHOTO_LIMIT) {
    toast(`一次最多 ${PHOTO_LIMIT} 张，已取前 ${PHOTO_LIMIT} 张`, "error");
  }
  photoState.images = [];
  $("#btn-recognize").disabled = true;
  $("#photo-name").textContent = "读取图片中…";
  for (const file of selected) {
    if (!file.type.startsWith("image/")) continue;
    try {
      photoState.images.push({ name: file.name, dataUrl: await prepareImage(file) });
    } catch (err) {
      toast(`${file.name}：${err.message}`, "error");
    }
  }
  renderPhotoThumbs();
}

async function submitPhotoJobs() {
  if (!photoState.images.length) return;
  const button = $("#btn-recognize");
  button.disabled = true;
  button.textContent = "提交中…";
  const hint = $("#photo-hint").value.trim();
  const jobs = [];
  let failed = 0;
  for (const image of photoState.images) {
    try {
      const data = await api("/api/ai/jobs", {
        method: "POST",
        body: JSON.stringify({ image: image.dataUrl, hint }),
      });
      jobs.push(data.job_id);
    } catch (_) {
      failed += 1;
    }
  }
  if (!jobs.length) {
    toast("提交失败，请检查图片大小或服务状态", "error");
    button.disabled = false;
    button.textContent = "提交后台识别";
    return;
  }
  closeOverlays();
  resetPhotoModal();
  toast(
    `已提交 ${jobs.length} 张，后台识别中${failed ? `，${failed} 张提交失败` : ""}`,
    failed ? "error" : "success"
  );
  pollJobs(jobs);
}

async function pollJobs(ids) {
  if (!aiPending.size) aiCreated = 0;
  ids.forEach((id) => aiPending.add(id));
  updateAiProgress();
  const pending = new Set(ids);
  let created = 0;
  const errors = [];
  while (pending.size) {
    await new Promise((resolve) => setTimeout(resolve, 2500));
    for (const id of [...pending]) {
      try {
        const job = await api(`/api/ai/jobs/${id}`);
        if (job.status === "done" || job.status === "error") {
          pending.delete(id);
          aiPending.delete(id);
          created += Number(job.created) || 0;
          aiCreated += Number(job.created) || 0;
          if (Array.isArray(job.errors)) errors.push(...job.errors);
          updateAiProgress();
        }
      } catch (_) {
        pending.delete(id);
        aiPending.delete(id);
        updateAiProgress();
      }
    }
  }
  const suffix = errors.length ? `，${errors.length} 个问题` : "";
  toast(
    created ? `后台识别完成，新增 ${created} 条${suffix}` : `后台识别完成，未新增记录${suffix}`,
    created ? "success" : "error"
  );
  if (!aiPending.size) {
    const text = aiCreated ? `识别完成，新增 ${aiCreated} 条` : "识别完成，未新增记录";
    showAiProgress(text);
    clearTimeout(pollJobs._hide);
    pollJobs._hide = setTimeout(() => {
      $("#ai-progress").classList.add("hidden");
      aiCreated = 0;
    }, 3500);
  }
  await refreshAll();
}

/* ---------- 复制 ---------- */

async function copyText(elementId) {
  const text = $(`#${elementId}`).textContent;
  try {
    await navigator.clipboard.writeText(text);
    toast("已复制", "success");
  } catch (_) {
    const area = document.createElement("textarea");
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand("copy");
    document.body.removeChild(area);
    toast("已复制", "success");
  }
}

/* ---------- 事件绑定 ---------- */

function bindEvents() {
  let searchTimer = null;
  $("#q").addEventListener("input", (event) => {
    clearTimeout(searchTimer);
    const value = event.target.value.trim();
    searchTimer = setTimeout(() => {
      state.q = value;
      state.page = 1;
      loadList().catch((err) => toast(err.message, "error"));
    }, 250);
  });

  $("#filter-field").addEventListener("change", (event) => {
    state.filterField = event.target.value;
    state.filterValue = "";
    syncDuplicateFieldOption(state.filterField);
    populateFilterValues();
    state.page = 1;
    loadList().catch((err) => toast(err.message, "error"));
  });

  $("#filter-value").addEventListener("change", (event) => {
    state.filterValue = event.target.value;
    updateFilterClear();
    state.page = 1;
    loadList().catch((err) => toast(err.message, "error"));
  });

  $("#filter-number").addEventListener("change", (event) => {
    state.filterValue = event.target.value.trim();
    updateFilterClear();
    state.page = 1;
    loadList().catch((err) => toast(err.message, "error"));
  });

  $("#filter-clear").addEventListener("click", clearFieldFilter);

  $("#form").elements.category.addEventListener("change", () => refreshSubcategories(""));

  $("#prev").addEventListener("click", () => {
    if (state.page <= 1) return;
    state.page -= 1;
    loadList().catch((err) => toast(err.message, "error"));
  });

  $("#next").addEventListener("click", () => {
    const totalPages = Math.max(1, Math.ceil(state.total / state.pageSize));
    if (state.page >= totalPages) return;
    state.page += 1;
    loadList().catch((err) => toast(err.message, "error"));
  });

  $("#btn-add").addEventListener("click", () => openEditor(null));
  $("#form").addEventListener("submit", submitForm);
  $("#form").elements.status.addEventListener("change", syncLocationState);

  $("#tbody").addEventListener("click", (event) => {
    const checkCell = event.target.closest("td.check");
    if (checkCell) {
      const box = checkCell.querySelector(".row-check");
      if (box && event.target !== box) {
        box.checked = !box.checked;
        box.dispatchEvent(new Event("change", { bubbles: true }));
      }
      return;
    }
    const tag = event.target.closest(".tag-btn");
    if (tag) {
      applyFieldFilter(tag.dataset.filterKind, tag.dataset.filterValue);
      return;
    }
    const button = event.target.closest("button[data-act]");
    if (button) {
      const row = state.rows.find((item) => String(item.id) === button.dataset.id);
      if (!row) return;
      if (button.dataset.act === "edit") openEditor(row);
      if (button.dataset.act === "delete") deleteRow(row);
      if (button.dataset.act === "image") openImage(row);
      if (button.dataset.act === "confirm") {
        markReviewed(row);
      }
      if (button.dataset.act === "merge") mergeRow(row);
      if (button.dataset.act === "ignore") ignoreMerge(row);
      return;
    }
    if (event.target.closest("input, a, label")) return;
    const tr = event.target.closest("tr[data-id]");
    if (!tr) return;
    const row = state.rows.find((item) => String(item.id) === tr.dataset.id);
    if (row) openEditor(row);
  });

  $("#tbody").addEventListener("change", (event) => {
    const box = event.target.closest(".row-check");
    if (!box) return;
    const id = Number(box.dataset.id);
    if (box.checked) state.selected.add(id);
    else state.selected.delete(id);
    updateBulkBar();
  });

  $("#check-all").addEventListener("change", (event) => {
    state.selected.clear();
    if (event.target.checked) {
      state.rows.forEach((row) => state.selected.add(Number(row.id)));
    }
    renderTable();
    updateBulkBar();
  });

  $("#bulk-confirm").addEventListener("click", bulkConfirm);
  $("#bulk-merge").addEventListener("click", bulkMerge);
  $("#bulk-delete").addEventListener("click", bulkDelete);

  $("#merge-confirm").addEventListener("click", confirmMerge);
  $("#merge-fields").addEventListener("change", (event) => {
    const select = event.target.closest("select.merge-select");
    if (!select) return;
    const custom = select.closest(".merge-field").querySelector(".merge-custom");
    if (!custom) return;
    const isCustom = select.value === "__custom__";
    custom.classList.toggle("hidden", !isCustom);
    if (isCustom) custom.focus();
  });

  document.querySelectorAll("th.sortable").forEach((th) => {
    th.addEventListener("click", () => {
      const field = th.dataset.sort;
      if (state.sort !== field) {
        state.sort = field;
        state.order = "asc";
      } else if (state.order === "asc") {
        state.order = "desc";
      } else {
        state.sort = "";
        state.order = "asc";
      }
      state.page = 1;
      loadList().catch((err) => toast(err.message, "error"));
    });
  });

  $("#btn-import").addEventListener("click", () => {
    $("#import-result").innerHTML = "";
    $("#file").value = "";
    $("#file-name").textContent = "未选择文件";
    openOverlay("#import-modal");
  });

  $("#file").addEventListener("change", (event) => {
    const file = event.target.files[0];
    if (!file) return;
    $("#file-name").textContent = file.name;
    importFile(file);
  });

  $("#btn-device").addEventListener("click", () => openOverlay("#device-modal"));
  $("#btn-photo").addEventListener("click", openPhotoModal);
  $("#btn-recognize").addEventListener("click", submitPhotoJobs);

  $("#photo-file").addEventListener("change", (event) => {
    if (event.target.files.length) handlePhotoFiles(event.target.files);
  });

  $("#photo-thumbs").addEventListener("click", (event) => {
    const del = event.target.closest("[data-del]");
    if (del) {
      photoState.images.splice(Number(del.dataset.del), 1);
      renderPhotoThumbs();
      return;
    }
    const thumbnail = event.target.closest("img[data-index]");
    if (!thumbnail) return;
    const image = photoState.images[Number(thumbnail.dataset.index)];
    if (!image) return;
    $("#image-title").textContent = "待识别原图";
    $("#image-meta").textContent = image.name;
    $("#image-full").src = image.dataUrl;
    openOverlay("#image-modal");
  });

  document.querySelectorAll("[data-close]").forEach((button) => {
    button.addEventListener("click", closeOverlays);
  });

  document.querySelectorAll("[data-close-image]").forEach((button) => {
    button.addEventListener("click", closeImageModal);
  });

  document.querySelectorAll(".overlay").forEach((overlay) => {
    overlay.addEventListener("click", (event) => {
      if (event.target !== overlay) return;
      if (overlay.id === "image-modal") closeImageModal();
      else closeOverlays();
    });
  });

  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", () => copyText(button.dataset.copy));
  });

  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") return;
    if (!$("#image-modal").classList.contains("hidden")) closeImageModal();
    else closeOverlays();
  });
}

function initDevicePanel() {
  const base = location.origin;
  $("#device-csv-url").textContent = `${base}/api/export.csv`;
  $("#device-watch-url").textContent = `${base}/api/watch?version=0&timeout=25`;
  $("#device-add-url").textContent = `POST ${base}/api/device/components`;
  $("#device-cmd").textContent = `python3 elf_client.py --server ${base} --out /opt/parts/components.csv`;
}

async function watchForChanges() {
  while (true) {
    const version = state.version;
    try {
      const data = await api(`/api/watch?version=${version}&timeout=25`);
      if (Number(data.version) > state.version) {
        await refreshAll();
      }
    } catch (_) {
      await new Promise((resolve) => setTimeout(resolve, 3000));
    }
  }
}

async function init() {
  bindEvents();
  initDevicePanel();
  try {
    await refreshAll();
  } catch (err) {
    toast(`加载失败：${err.message}`, "error");
  }
  watchForChanges();
}

document.addEventListener("DOMContentLoaded", init);
