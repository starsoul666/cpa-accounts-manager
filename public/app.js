const state = {
  files: [],
  jobId: "",
  pollTimer: 0,
  job: null,
};

const $ = (id) => document.getElementById(id);

const els = {
  fileInput: $("fileInput"),
  dirInput: $("dirInput"),
  authDirInput: $("authDirInput"),
  accountLimitInput: $("accountLimitInput"),
  startBtn: $("startBtn"),
  stopBtn: $("stopBtn"),
  fileFeedback: $("fileFeedback"),
  detectToggle: $("detectToggle"),
  syncToggle: $("syncToggle"),
  phaseText: $("phaseText"),
  countText: $("countText"),
  progressPct: $("progressPct"),
  progressBar: $("progressBar"),
  currentText: $("currentText"),
  statImportable: $("statImportable"),
  statAbnormal: $("statAbnormal"),
  statExists: $("statExists"),
  statInvalid: $("statInvalid"),
  selectedText: $("selectedText"),
  selectAllBtn: $("selectAllBtn"),
  selectNormalBtn: $("selectNormalBtn"),
  clearSelectBtn: $("clearSelectBtn"),
  importBtn: $("importBtn"),
  tagsInput: $("tagsInput"),
  list: $("list"),
  toast: $("toast"),
};

function toast(message) {
  els.toast.textContent = message;
  els.toast.classList.add("show");
  setTimeout(() => els.toast.classList.remove("show"), 2200);
}

function statusLabel(status) {
  return {
    pending: "待导入",
    checking: "检测中",
    normal: "正常",
    abnormal: "异常",
    exists: "已存在",
    invalid: "无效账号",
    imported: "已导入",
  }[status] || status;
}

function quotaText(row) {
  const quota = row.quota;
  if (!quota) return "";
  if (quota.state === "available") return "额度可用";
  if (quota.state === "exhausted") return `额度耗尽，恢复：${quota.resetAt || "未知"}`;
  if (quota.state === "rate_limited") return "短时限流";
  return quota.message || "额度未知";
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function addFiles(fileList) {
  const incoming = Array.from(fileList || []).filter((file) => /\.(json|zip)$/i.test(file.name));
  const seen = new Set(state.files.map((file) => `${file.webkitRelativePath || file.name}:${file.size}`));
  for (const file of incoming) {
    const key = `${file.webkitRelativePath || file.name}:${file.size}`;
    if (!seen.has(key)) {
      state.files.push(file);
      seen.add(key);
    }
  }
  renderFileFeedback();
  toast(`已选择 ${state.files.length} 个文件`);
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes)) return "0 B";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function renderFileFeedback() {
  if (!state.files.length) {
    els.fileFeedback.textContent = "尚未选择文件";
    return;
  }
  const totalSize = state.files.reduce((sum, file) => sum + file.size, 0);
  const names = state.files.slice(0, 4).map((file) => file.webkitRelativePath || file.name).join("、");
  const more = state.files.length > 4 ? ` 等 ${state.files.length} 个文件` : "";
  els.fileFeedback.textContent = `已选择 ${state.files.length} 个文件，共 ${formatBytes(totalSize)}：${names}${more}`;
}

function render(job) {
  state.job = job;
  const total = job?.total || 0;
  const progress = job?.progress || 0;
  const percent = total ? Math.min(100, Math.round((progress / total) * 100)) : 0;
  const currentText = job?.current ? `当前：${job.current}` : (job?.notice ? `提示：${job.notice}` : "当前：-");
  els.phaseText.textContent = job?.phase || "等待导入";
  els.countText.textContent = `${progress}/${total}`;
  els.progressPct.textContent = `${percent}%`;
  els.progressBar.style.width = `${percent}%`;
  els.currentText.textContent = currentText;
  els.statImportable.textContent = job?.stats?.importable || 0;
  els.statAbnormal.textContent = job?.stats?.abnormal || 0;
  els.statExists.textContent = job?.stats?.exists || 0;
  els.statInvalid.textContent = job?.stats?.invalid || 0;
  els.selectedText.textContent = `已选 ${job?.selected || 0}/${total}`;
  els.stopBtn.disabled = job?.state !== "running" || job?.phase === "正在停止";

  if (!job?.rows?.length) {
    els.list.innerHTML = `<div class="empty">尚未解析账号</div>`;
    return;
  }

  els.list.innerHTML = job.rows.map((row) => {
    const disabled = ["invalid", "abnormal", "exists", "imported", "checking"].includes(row.status) ? "disabled" : "";
    const messageClass = ["normal", "pending", "imported"].includes(row.status) ? "message ok" : "message";
    const quota = quotaText(row);
    return `
      <article class="account-row">
        <input type="checkbox" data-id="${escapeHtml(row.id)}" ${row.selected ? "checked" : ""} ${disabled}>
        <div class="account-main">
          <div class="account-title">
            <strong>${escapeHtml(row.name)}</strong>
            <span>${escapeHtml(row.provider)}</span>
            ${quota ? `<span class="quota-pill">${escapeHtml(quota)}</span>` : ""}
          </div>
          <div class="account-meta">
            ${escapeHtml(row.fileName)}
            <span class="status-text status-${escapeHtml(row.status)}">${escapeHtml(statusLabel(row.status))}</span>
          </div>
          <div class="${messageClass}">${escapeHtml(row.message || "")}</div>
        </div>
      </article>
    `;
  }).join("");
}

async function api(path, options = {}) {
  const isFormData = options.body instanceof FormData;
  const response = await fetch(path, {
    ...options,
    headers: isFormData ? (options.headers || {}) : {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

async function pollJob() {
  if (!state.jobId) return;
  const job = await api(`/api/jobs/${state.jobId}`);
  render(job);
  if (job.state === "running") {
    state.pollTimer = window.setTimeout(pollJob, 700);
  } else {
    state.pollTimer = 0;
    if (job.error) toast(job.error);
  }
}

async function startScan() {
  if (!state.files.length) {
    toast("先选择 JSON、ZIP 或本地目录");
    return;
  }
  els.startBtn.disabled = true;
  els.stopBtn.disabled = false;
  els.startBtn.textContent = "上传文件中";
  try {
    const form = new FormData();
    form.append("options", JSON.stringify({
      detect: els.detectToggle.checked,
      sync: els.syncToggle.checked,
      tags: els.tagsInput.value,
      authDir: els.authDirInput.value.trim(),
      accountLimit: els.accountLimitInput.value.trim(),
    }));
    for (const file of state.files) {
      form.append("files", file, file.webkitRelativePath || file.name);
    }
    const result = await api("/api/jobs", {
      method: "POST",
      body: form,
    });
    state.jobId = result.id;
    clearTimeout(state.pollTimer);
    await pollJob();
  } catch (error) {
    toast(error.message);
  } finally {
    els.startBtn.disabled = false;
    els.stopBtn.disabled = state.job?.state !== "running";
    els.startBtn.textContent = "开始解析";
  }
}

async function stopScan() {
  if (!state.jobId) return;
  els.stopBtn.disabled = true;
  try {
    const job = await api(`/api/jobs/${state.jobId}/cancel`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    render(job);
    toast("已发送停止解析指令");
  } catch (error) {
    toast(error.message);
  }
}

async function selectMode(mode) {
  if (!state.jobId) return;
  const job = await api(`/api/jobs/${state.jobId}/select`, {
    method: "POST",
    body: JSON.stringify({ mode }),
  });
  render(job);
}

async function importSelected() {
  if (!state.job) return;
  const ids = state.job.rows.filter((row) => row.selected).map((row) => row.id);
  if (!ids.length) {
    toast("没有选择可导入账号");
    return;
  }
  if (!els.syncToggle.checked) {
    toast("已关闭同步加入 API 服务");
    return;
  }
  els.importBtn.disabled = true;
  try {
    const result = await api(`/api/jobs/${state.jobId}/import`, {
      method: "POST",
      body: JSON.stringify({ ids, tags: els.tagsInput.value }),
    });
    render(result.job);
    toast(`已导入 ${result.imported} 个账号`);
  } catch (error) {
    toast(error.message);
  } finally {
    els.importBtn.disabled = false;
  }
}

els.fileInput.addEventListener("change", (event) => addFiles(event.target.files));
els.dirInput.addEventListener("change", (event) => addFiles(event.target.files));
els.startBtn.addEventListener("click", startScan);
els.stopBtn.addEventListener("click", stopScan);
els.selectAllBtn.addEventListener("click", () => selectMode("all"));
els.selectNormalBtn.addEventListener("click", () => selectMode("normal"));
els.clearSelectBtn.addEventListener("click", () => selectMode("none"));
els.importBtn.addEventListener("click", importSelected);
els.list.addEventListener("change", (event) => {
  const checkbox = event.target.closest("input[type='checkbox'][data-id]");
  if (!checkbox || !state.job) return;
  const row = state.job.rows.find((item) => item.id === checkbox.dataset.id);
  if (row) row.selected = checkbox.checked;
  render(state.job);
});

async function init() {
  render(null);
  renderFileFeedback();
  try {
    const config = await api("/api/config");
    els.authDirInput.value = config.authDir;
    els.accountLimitInput.value = String(config.accountLimit || 500);
  } catch {
    els.authDirInput.value = "~/.cli-proxy-api";
    els.accountLimitInput.value = "500";
  }
}

init();
