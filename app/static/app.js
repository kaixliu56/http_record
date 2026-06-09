const recordsEl = document.querySelector("#records");
const recordOutputEl = document.querySelector("#recordOutput");
const replayOutputEl = document.querySelector("#replayOutput");
const form = document.querySelector("#requestForm");
const navItems = document.querySelectorAll(".nav-item");
const views = document.querySelectorAll(".view");

function switchView(viewId) {
  for (const item of navItems) {
    item.classList.toggle("active", item.dataset.view === viewId);
  }
  for (const view of views) {
    view.classList.toggle("active", view.id === viewId);
  }
}

function show(data, target = recordOutputEl) {
  target.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
}

function getPayload() {
  return {
    name: document.querySelector("#name").value.trim(),
    url: document.querySelector("#url").value.trim(),
    raw_packet: document.querySelector("#rawPacket").value,
    tags: document.querySelector("#tags").value.split(",").map((item) => item.trim()).filter(Boolean),
    notes: document.querySelector("#notes").value.trim(),
  };
}

function setPayload(record) {
  document.querySelector("#recordId").value = record.id || "";
  document.querySelector("#name").value = record.name || "";
  document.querySelector("#url").value = record.url || "";
  document.querySelector("#rawPacket").value = record.raw_packet || "";
  document.querySelector("#tags").value = (record.tags || []).join(", ");
  document.querySelector("#notes").value = record.notes || "";
}

for (const item of navItems) {
  item.addEventListener("click", () => switchView(item.dataset.view));
}

function replayOptions() {
  return {
    interval_seconds: Number(document.querySelector("#interval").value || 0),
    timeout_seconds: Number(document.querySelector("#timeout").value || 10),
    retry_count: Number(document.querySelector("#retry").value || 0),
  };
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) {
    throw new Error(data?.detail || response.statusText);
  }
  return data;
}

async function loadRecords() {
  const records = await api("/api/requests");
  recordsEl.innerHTML = "";
  for (const record of records) {
    const row = document.createElement("tr");
    row.innerHTML = `
      <td>${record.id}</td>
      <td>${record.name || ""}</td>
      <td>${record.method}</td>
      <td class="url">${record.url}</td>
      <td>${(record.tags || []).join(", ")}</td>
      <td>${record.created_at}</td>
      <td><div class="cell-actions">
        <button class="secondary" data-action="view">详情</button>
        <button class="secondary" data-action="edit">编辑</button>
        <button data-action="replay">回放</button>
        <button class="danger" data-action="delete">删除</button>
      </div></td>
    `;
    row.querySelector('[data-action="view"]').addEventListener("click", () => show(record, replayOutputEl));
    row.querySelector('[data-action="edit"]').addEventListener("click", () => {
      setPayload(record);
      switchView("recordView");
      show("已载入记录，可编辑后保存。", recordOutputEl);
    });
    row.querySelector('[data-action="replay"]').addEventListener("click", async () => {
      show("正在回放...", replayOutputEl);
      const result = await api(`/api/requests/${record.id}/replay`, {
        method: "POST",
        body: JSON.stringify(replayOptions()),
      });
      show(result.response_text || result, replayOutputEl);
    });
    row.querySelector('[data-action="delete"]').addEventListener("click", async () => {
      if (!confirm("确认删除这条请求记录？")) return;
      await api(`/api/requests/${record.id}`, { method: "DELETE" });
      await loadRecords();
    });
    recordsEl.appendChild(row);
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  try {
    const recordId = document.querySelector("#recordId").value;
    const payload = getPayload();
    const path = recordId ? `/api/requests/${recordId}` : "/api/requests";
    const method = recordId ? "PUT" : "POST";
    const saved = await api(path, { method, body: JSON.stringify(payload) });
    show(saved, recordOutputEl);
    setPayload({});
    await loadRecords();
  } catch (error) {
    show(`保存失败: ${error.message}`, recordOutputEl);
  }
});

document.querySelector("#testBtn").addEventListener("click", async () => {
  try {
    show("正在测试...", recordOutputEl);
    const result = await api("/api/test-request", {
      method: "POST",
      body: JSON.stringify(getPayload()),
    });
    show(result.response_text || result, recordOutputEl);
  } catch (error) {
    show(`测试失败: ${error.message}`, recordOutputEl);
  }
});

document.querySelector("#resetBtn").addEventListener("click", () => setPayload({}));

document.querySelector("#replayAllBtn").addEventListener("click", async () => {
  try {
    show("正在批量回放...", replayOutputEl);
    const results = await api("/api/replay", {
      method: "POST",
      body: JSON.stringify(replayOptions()),
    });
    show(results.map((item) => item.response_text || JSON.stringify(item, null, 2)).join("\n\n-----\n\n"), replayOutputEl);
  } catch (error) {
    show(`批量回放失败: ${error.message}`, replayOutputEl);
  }
});

document.querySelector("#importFile").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const formData = new FormData();
  formData.append("file", file);
  try {
    const response = await fetch("/api/requests-import", { method: "POST", body: formData });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || response.statusText);
    show(data, replayOutputEl);
    switchView("replayView");
    await loadRecords();
  } catch (error) {
    show(`导入失败: ${error.message}`, replayOutputEl);
  } finally {
    event.target.value = "";
  }
});

loadRecords().catch((error) => show(`加载失败: ${error.message}`, replayOutputEl));
