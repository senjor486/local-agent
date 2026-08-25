const $ = (id) => document.getElementById(id);

const TOKEN_KEY = "localagent_token";
const USER_KEY = "localagent_user";
const authShell = $("auth-shell");
const appShell = $("app-shell");
const authError = $("auth-error");
const agentLabels = {};
let teamsCache = [];
let selectedTeamId = null;
const statusLabels = {
  idle: "idle",
  pending: "pending",
  running: "running",
  cancelling: "cancelling",
  completed: "completed",
  failed: "failed",
  cancelled: "cancelled",
};

let token = localStorage.getItem(TOKEN_KEY);
let user = readStoredUser();
let currentSessionId = null;
let currentRunId = null;
let currentAssistantNode = null;
let currentStreamAbort = null;
let currentTodoNode = null;
let currentTodos = [];
let activityStatusNode = null;
let sessionsCache = [];
let projectsCache = [];
let selectedProjectId = null;
let runtimeSnapshot = null;
let pendingAttachments = [];
let pendingAttachmentUploads = [];
let pendingApprovalPoller = null;
let historyLoadAbort = null;
let historyLoadVersion = 0;
let runEventSyncTimer = null;
const renderedRunEventIds = new Set();
let personaPresets = [];
let activePersonaPresetId = "";
let activeApprovals = [];
let activeApprovalIndex = 0;
let currentRunStatus = "idle";
let skillsCache = [];
let selectedSkillId = null;
let selectedSkillFiles = {};
let selectedSkillPath = "";
let latestSkillPreview = null;
const collapsedSkillFolders = new Set();
const inlineActivities = new Map();
let adminMcpRoles = [];
let adminMcpServers = [];
const RUN_EVENT_REPLAY_LIMIT = 200;
const EVENT_RENDER_TEXT_LIMIT = 5000;

function browserTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Shanghai";
  } catch {
    return "Asia/Shanghai";
  }
}

function readStoredUser() {
  try {
    return JSON.parse(localStorage.getItem(USER_KEY) || "null");
  } catch {
    return null;
  }
}

function showAuthenticatedShell() {
  authShell.classList.add("hidden");
  appShell.classList.remove("hidden");
}

function showAuthShell() {
  appShell.classList.add("hidden");
  authShell.classList.remove("hidden");
}

function showChatView() {
  appShell.classList.remove("settings-mode");
  $("user-menu").classList.add("hidden");
  $("chat-view").classList.remove("hidden");
  $("inspector-pane").classList.remove("hidden");
  $("sessions-pane").classList.remove("hidden");
  $("settings-view").classList.add("hidden");
}

function showSettingsView() {
  appShell.classList.add("settings-mode");
  $("user-menu").classList.add("hidden");
  $("chat-view").classList.add("hidden");
  $("inspector-pane").classList.add("hidden");
  $("sessions-pane").classList.add("hidden");
  $("settings-view").classList.remove("hidden");
  loadSettingsPage();
}

function setAuthMode(mode) {
  const login = mode === "login";
  $("show-login").classList.toggle("active", login);
  $("show-register").classList.toggle("active", !login);
  $("login-form").classList.toggle("hidden", !login);
  $("register-form").classList.toggle("hidden", login);
  setAuthError("");
}

function setAuthError(message = "") {
  authError.textContent = message;
  authError.classList.toggle("hidden", !message);
}

function clearAuth() {
  token = null;
  user = null;
  localStorage.removeItem(TOKEN_KEY);
  localStorage.removeItem(USER_KEY);
  if (currentStreamAbort) currentStreamAbort.abort();
  resetWorkspace();
  showAuthShell();
}

async function apiFetch(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (token) headers.set("Authorization", `Bearer ${token}`);
  const response = await fetch(path, { ...options, headers });
  if (response.status === 401) {
    clearAuth();
    throw new Error("login expired");
  }
  return response;
}

function shortId(value, fallback = "none") {
  return value ? value.slice(0, 10) : fallback;
}

function setStatus(status) {
  const label = statusLabels[status] || status || "idle";
  currentRunStatus = label;
  $("run-status-pill").textContent = label;
  $("run-status-pill").className = `status-pill ${label}`;
  $("cancel-run").disabled = !["pending", "running", "cancelling"].includes(label);
  $("send-button").disabled = ["pending", "running", "cancelling"].includes(label);
  schedulePendingApprovalPolling();
}

function schedulePendingApprovalPolling() {
  const shouldPoll = token && currentSessionId && ["pending", "running", "cancelling"].includes(currentRunStatus);
  if (shouldPoll && !pendingApprovalPoller) {
    pendingApprovalPoller = setInterval(() => loadPendingApprovals(), 2500);
    loadPendingApprovals();
  } else if (!shouldPoll && pendingApprovalPoller) {
    clearInterval(pendingApprovalPoller);
    pendingApprovalPoller = null;
  }
}

function updateRuntimeViews() {
  $("active-run").textContent = currentRunId ? `运行 ${shortId(currentRunId)}` : "暂无运行";
  $("session-id-view").textContent = shortId(currentSessionId, "新会话");
  $("run-id-view").textContent = shortId(currentRunId);
  $("user-view").textContent = user ? user.display_name || user.username : "匿名";
  $("user-menu-button").textContent = user ? (user.display_name || user.username || "U").slice(0, 1).toUpperCase() : "U";
}

function updateRunMetrics(payload = {}) {
  if (Object.hasOwn(payload, "event_count")) $("event-count-view").textContent = String(payload.event_count);
  if (Object.hasOwn(payload, "tool_calls")) $("tool-count-view").textContent = String(payload.tool_calls);
}

function resetWorkspace() {
  historyLoadVersion += 1;
  if (historyLoadAbort) {
    historyLoadAbort.abort();
    historyLoadAbort = null;
  }
  if (currentStreamAbort) {
    currentStreamAbort.abort();
    currentStreamAbort = null;
  }
  stopRunEventSync();
  renderedRunEventIds.clear();
  currentSessionId = null;
  currentRunId = null;
  selectedTeamId = null;
  currentAssistantNode = null;
  currentTodoNode = null;
  currentTodos = [];
  activityStatusNode = null;
  runtimeSnapshot = null;
  clearPendingAttachments();
  clearApprovalDock();
  inlineActivities.clear();
  $("active-session").textContent = "新会话";
  $("active-agent-label").textContent = agentLabels[$("agent").value] || "Fast Agent";
  $("message-stream").innerHTML = "";
  $("event-log").innerHTML = "";
  setStatus("idle");
  updateRunMetrics({ event_count: 0, tool_calls: 0 });
  updateRuntimeViews();
  renderEmptyMessage();
  renderEmptyEvents();
  renderRuntimePanels(null);
  renderSessions(sessionsCache);
  updateTeamSelectorVisibility();
  showChatView();
}

function resetRunVisualState({ removeExisting = false } = {}) {
  currentAssistantNode = null;
  currentTodoNode = null;
  currentTodos = [];
  activityStatusNode = null;
  inlineActivities.clear();
  if (removeExisting) {
    $("message-stream").querySelectorAll(".todo-panel, .inline-activity").forEach((node) => node.remove());
  }
}

function renderEmptyMessage() {
  if ($("message-stream").children.length) return;
  const node = document.createElement("div");
  node.className = "empty-state";
  node.textContent = "发送一条消息后，这里会显示用户输入、Agent 回复和运行过程。";
  $("message-stream").appendChild(node);
}

function renderEmptyEvents() {
  if ($("event-log").children.length) return;
  const node = document.createElement("div");
  node.className = "empty-state compact";
  node.textContent = "运行事件会在这里出现。";
  $("event-log").appendChild(node);
}

function removeEmpty(container) {
  const node = container.querySelector(".empty-state");
  if (node) node.remove();
}

function appendMessage(role, content, attachments = []) {
  removeEmpty($("message-stream"));
  if (role === "assistant") activityStatusNode = null;
  if (role === "assistant") {
    const lastMessage = $("message-stream").lastElementChild;
    if (lastMessage?.classList?.contains("assistant")) {
      const body = lastMessage.querySelector(".message-body");
      if (body) {
        const previous = body.dataset.rawContent || body.textContent || "";
        const separator = previous && content ? "\n\n" : "";
        body.dataset.rawContent = `${previous}${separator}${content || ""}`;
        renderMessageContent(body, body.dataset.rawContent);
        $("message-stream").scrollTop = $("message-stream").scrollHeight;
        return body;
      }
    }
  }
  const row = document.createElement("article");
  row.className = `message ${role}`;
  const label = document.createElement("div");
  label.className = "message-label";
  label.textContent = role === "user" ? "You" : "LocalAgent";
  const body = document.createElement("div");
  body.className = "message-body";
  if (role === "assistant") body.dataset.rawContent = String(content || "");
  renderMessageContent(body, content);
  row.append(label, body);
  const attachmentNode = renderMessageAttachments(attachments);
  if (attachmentNode) row.appendChild(attachmentNode);
  $("message-stream").appendChild(row);
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
  return body;
}

function renderMessageAttachments(attachments = []) {
  const images = attachments.filter(isImageAttachment);
  if (!images.length) return null;
  const grid = document.createElement("div");
  grid.className = "message-attachments";
  for (const attachment of images) {
    const link = document.createElement("a");
    link.href = attachment.url;
    link.target = "_blank";
    link.rel = "noopener";
    link.className = "message-attachment";
    const img = document.createElement("img");
    img.src = attachment.url;
    img.alt = attachment.name || "图片附件";
    const caption = document.createElement("span");
    caption.textContent = attachment.name || "图片附件";
    link.append(img, caption);
    grid.appendChild(link);
  }
  return grid;
}

function renderMessageContent(node, content) {
  const text = String(content || "");
  node.textContent = "";
  const patterns = [
    {
      pattern: /\[([^\]]+)\]\(([^)\s]+)\)/g,
      href: (match) => match[2],
      label: (match) => match[1],
    },
    {
      pattern: /(\/api\/upload\/file\/[^\s)]+|https?:\/\/[^\s)]+)/g,
      href: (match) => match[1],
      label: (match) => match[1],
    },
  ];

  const spans = [];
  for (const { pattern, href, label } of patterns) {
    for (const match of text.matchAll(pattern)) {
      spans.push({
        start: match.index,
        end: match.index + match[0].length,
        href: href(match),
        label: label(match),
      });
    }
  }

  spans.sort((a, b) => a.start - b.start || b.end - a.end);
  const filtered = [];
  let lastEnd = -1;
  for (const span of spans) {
    if (span.start < lastEnd) continue;
    filtered.push(span);
    lastEnd = span.end;
  }

  let cursor = 0;
  for (const span of filtered) {
    if (span.start > cursor) {
      node.appendChild(document.createTextNode(text.slice(cursor, span.start)));
    }
    const link = document.createElement("a");
    link.href = new URL(span.href, window.location.origin).href;
    link.target = "_blank";
    link.rel = "noopener";
    link.textContent = span.label || span.href;
    node.appendChild(link);
    cursor = span.end;
  }
  if (cursor < text.length) {
    node.appendChild(document.createTextNode(text.slice(cursor)));
  }
}

function isImageAttachment(attachment) {
  const mimeType = attachment?.mime_type || attachment?.mimeType || "";
  const type = attachment?.type || "";
  return String(mimeType).startsWith("image/") || type === "image";
}

function imageExtension(mimeType = "") {
  const normalized = String(mimeType).toLowerCase();
  if (normalized.includes("jpeg")) return "jpg";
  if (normalized.includes("webp")) return "webp";
  if (normalized.includes("gif")) return "gif";
  return "png";
}

function normalizeImageFile(file) {
  if (file.name) return file;
  const name = `pasted-image-${Date.now()}.${imageExtension(file.type)}`;
  return new File([file], name, { type: file.type || "image/png" });
}

function clearPendingAttachments() {
  pendingAttachments = [];
  pendingAttachmentUploads = [];
  renderAttachmentPreview();
}

function removePendingAttachment(localId) {
  pendingAttachments = pendingAttachments.filter((attachment) => attachment.local_id !== localId);
  renderAttachmentPreview();
}

function renderAttachmentPreview() {
  const container = $("attachment-preview");
  if (!container) return;
  container.innerHTML = "";
  container.classList.toggle("hidden", pendingAttachments.length === 0);
  for (const attachment of pendingAttachments) {
    const chip = document.createElement("div");
    chip.className = `attachment-chip ${attachment.uploading ? "uploading" : ""} ${attachment.error ? "failed" : ""}`;
    if (attachment.preview_url || attachment.url) {
      const img = document.createElement("img");
      img.src = attachment.preview_url || attachment.url;
      img.alt = attachment.name || "图片附件";
      chip.appendChild(img);
    }
    const meta = document.createElement("span");
    meta.textContent = attachment.error
      ? `上传失败：${attachment.error}`
      : attachment.uploading
        ? `上传中：${attachment.name}`
        : attachment.name || "图片附件";
    const remove = document.createElement("button");
    remove.type = "button";
    remove.textContent = "移除";
    remove.addEventListener("click", () => removePendingAttachment(attachment.local_id));
    chip.append(meta, remove);
    container.appendChild(chip);
  }
}

async function uploadImageAttachment(file, localId) {
  const imageFile = normalizeImageFile(file);
  const body = new FormData();
  body.set("file", imageFile);
  const response = await apiFetch("/api/upload/file", { method: "POST", body });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || `上传失败：HTTP ${response.status}`);
  }
  const index = pendingAttachments.findIndex((attachment) => attachment.local_id === localId);
  if (index < 0) return null;
  const uploaded = {
    local_id: localId,
    key: data.key,
    url: data.url,
    name: data.name || imageFile.name,
    type: data.type || "image",
    mime_type: data.mime_type || imageFile.type || "image/png",
    size: data.size || imageFile.size,
  };
  pendingAttachments[index] = uploaded;
  renderAttachmentPreview();
  return uploaded;
}

function queueImageFiles(files) {
  const images = Array.from(files || []).filter((file) => String(file.type || "").startsWith("image/"));
  if (!images.length) return;
  for (const file of images) {
    const imageFile = normalizeImageFile(file);
    const localId = crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random()}`;
    const previewUrl = URL.createObjectURL(imageFile);
    pendingAttachments.push({
      local_id: localId,
      name: imageFile.name,
      type: "image",
      mime_type: imageFile.type || "image/png",
      size: imageFile.size,
      preview_url: previewUrl,
      uploading: true,
    });
    const uploadPromise = uploadImageAttachment(imageFile, localId).catch((error) => {
      const index = pendingAttachments.findIndex((attachment) => attachment.local_id === localId);
      if (index >= 0) {
        pendingAttachments[index] = {
          ...pendingAttachments[index],
          uploading: false,
          error: error.message || String(error),
        };
        renderAttachmentPreview();
      }
      throw error;
    });
    pendingAttachmentUploads.push(uploadPromise);
  }
  renderAttachmentPreview();
}

async function waitForAttachmentUploads() {
  const uploads = pendingAttachmentUploads;
  if (!uploads.length) return;
  await Promise.allSettled(uploads);
  pendingAttachmentUploads = [];
  const failed = pendingAttachments.find((attachment) => attachment.error);
  if (failed) throw new Error(`图片上传失败：${failed.error}`);
}

function getReadyAttachments() {
  return pendingAttachments
    .filter((attachment) => !attachment.uploading && !attachment.error && attachment.url)
    .map(({ local_id, preview_url, uploading, error, ...attachment }) => attachment);
}

function handleImagePaste(event) {
  const items = Array.from(event.clipboardData?.items || []);
  const files = items
    .filter((item) => item.kind === "file" && String(item.type || "").startsWith("image/"))
    .map((item) => item.getAsFile())
    .filter(Boolean);
  if (!files.length) return;
  queueImageFiles(files);
}

function inlineActivityKey(type, data) {
  if (type.startsWith("sandbox:")) return "sandbox:lifecycle";
  if (type === "task:status" && String(data.status || "").startsWith("mcp:")) return "mcp:lifecycle";
  if (type.startsWith("tool:")) return `tool:${data.name || data.display_name || data.tool || Date.now()}`;
  return `${type}:${data.name || data.status || data.sandbox_id || Date.now()}`;
}

function appendInlineActivity(type, data, state = "running") {
  removeEmpty($("message-stream"));
  const activityKey = inlineActivityKey(type, data);
  let node = inlineActivities.get(activityKey);
  if (!node) {
    node = document.createElement("button");
    node.type = "button";
    node.className = "inline-activity";
    inlineActivities.set(activityKey, node);
    $("message-stream").appendChild(node);
  }
  activityStatusNode = node;
  const icon = state === "failed" ? "!" : state === "completed" ? "OK" : "...";
  const label = type.startsWith("tool:")
    ? `${type === "tool:start" ? "执行" : state === "failed" ? "失败" : "完成"} ${data.display_name || data.name || data.tool || "tool"}`
    : data.status || type;
  const rawArgs = data.arguments || data.args;
  const args = summarizeInlineArgs(rawArgs);
  const fullDetail = {
    event: type,
    state,
    ...data,
  };
  node.className = `inline-activity ${state}`;
  node.title = `${label}${rawArgs ? ` ${JSON.stringify(rawArgs)}` : ""}`;
  node.innerHTML = "";
  node.onclick = () => showActivityDetail(label, fullDetail);
  const summary = document.createElement("span");
  summary.className = "activity-summary";
  const stateNode = document.createElement("b");
  stateNode.textContent = icon;
  const labelNode = document.createElement("span");
  labelNode.className = "activity-line";
  labelNode.textContent = truncateText(`${label}${args ? ` - ${args}` : ""}`, 96);
  const hint = document.createElement("em");
  hint.textContent = "详情";
  summary.append(stateNode, labelNode, hint);
  node.append(summary);
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function showActivityDetail(title, detail) {
  const modal = $("activity-detail-modal");
  if (!modal) return;
  $("activity-detail-title").textContent = title || "事件详情";
  $("activity-detail-content").textContent = JSON.stringify(detail || {}, null, 2);
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
}

function hideActivityDetail() {
  const modal = $("activity-detail-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("aria-hidden", "true");
}

function normalizeApprovalFields(data = {}) {
  const fields = Array.isArray(data.fields) ? data.fields : [];
  if (fields.length) return fields;
  if (Array.isArray(data.choices) && data.choices.length) {
    return [{ name: "choice", label: "请选择", type: "select", options: data.choices, default: data.default, required: true }];
  }
  return [{ name: "response", label: "回复", type: data.type === "confirm" ? "checkbox" : "text", default: data.default, required: true }];
}

function renderApprovalField(field) {
  const wrapper = document.createElement("label");
  wrapper.className = "approval-field";
  wrapper.dataset.fieldName = field.name || "response";
  const caption = document.createElement("span");
  caption.textContent = `${field.label || field.name || "回复"}${field.required === false ? "" : " *"}`;
  wrapper.appendChild(caption);
  const type = String(field.type || "text");
  let input;
  if (type === "textarea") {
    input = document.createElement("textarea");
    input.rows = 4;
  } else if (type === "select" || type === "multi_select") {
    input = document.createElement("select");
    input.multiple = type === "multi_select";
    for (const option of field.options || []) {
      const node = document.createElement("option");
      node.value = String(option);
      node.textContent = String(option);
      if (Array.isArray(field.default) ? field.default.includes(option) : field.default === option) node.selected = true;
      input.appendChild(node);
    }
  } else {
    input = document.createElement("input");
    input.type = type === "number" ? "number" : type === "checkbox" ? "checkbox" : "text";
  }
  input.name = field.name || "response";
  if (field.placeholder) input.placeholder = field.placeholder;
  if (field.required !== false && input.type !== "checkbox") input.required = true;
  if (field.default !== undefined && field.default !== null && input.type !== "checkbox" && input.tagName !== "SELECT") input.value = String(field.default);
  if (input.type === "checkbox") input.checked = Boolean(field.default);
  wrapper.appendChild(input);
  return wrapper;
}

function collectApprovalValues(form, fields) {
  const values = {};
  for (const field of fields) {
    const name = field.name || "response";
    const input = form.elements[name];
    if (!input) continue;
    if (input instanceof RadioNodeList) continue;
    if (input.type === "checkbox") values[name] = input.checked;
    else if (input.tagName === "SELECT" && input.multiple) values[name] = Array.from(input.selectedOptions).map((option) => option.value);
    else if (input.type === "number") values[name] = input.value === "" ? null : Number(input.value);
    else values[name] = input.value;
  }
  return values;
}

async function submitApprovalResponse(approvalId, approved, values = {}) {
  const params = new URLSearchParams({ approved: String(Boolean(approved)), response: JSON.stringify(values) });
  const response = await apiFetch(`/human/${encodeURIComponent(approvalId)}/respond?${params.toString()}`, { method: "POST" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "提交人工确认失败。");
  return data;
}

function appendApprovalRequest(data = {}) {
  const normalized = normalizeApprovalRequest(data);
  if (!normalized.id) return;
  addApprovalRequestToDock(normalized);
  return;
  if (document.querySelector(`[data-approval-id="${CSS.escape(String(data.id))}"]`)) return;
  removeEmpty($("message-stream"));
  const fields = normalizeApprovalFields(data);
  const card = document.createElement("section");
  card.className = "approval-card";
  card.dataset.approvalId = String(data.id);
  const header = document.createElement("div");
  header.className = "approval-header";
  header.innerHTML = `<strong>需要你补充信息</strong><span>${escapeHtml(data.timeout ? `${data.timeout}s 超时` : "等待输入")}</span>`;
  const message = document.createElement("p");
  message.textContent = data.message || "Agent 需要人工确认后继续。";
  const form = document.createElement("form");
  form.className = "approval-form";
  for (const field of fields) form.appendChild(renderApprovalField(field));
  const actions = document.createElement("div");
  actions.className = "approval-actions";
  const reject = document.createElement("button");
  reject.type = "button";
  reject.className = "ghost-button";
  reject.textContent = "取消";
  const submit = document.createElement("button");
  submit.type = "submit";
  submit.className = "primary-button";
  submit.textContent = "提交并继续";
  actions.append(reject, submit);
  form.appendChild(actions);
  const status = document.createElement("div");
  status.className = "approval-status";
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    reject.disabled = true;
    status.textContent = "正在提交...";
    try {
      await submitApprovalResponse(data.id, true, collectApprovalValues(form, fields));
      card.classList.add("answered");
      status.textContent = "已提交，Agent 会继续执行。";
    } catch (error) {
      submit.disabled = false;
      reject.disabled = false;
      status.textContent = error.message || "提交失败。";
    }
  });
  reject.addEventListener("click", async () => {
    submit.disabled = true;
    reject.disabled = true;
    status.textContent = "正在拒绝...";
    try {
      await submitApprovalResponse(data.id, false, {});
      card.classList.add("answered");
      status.textContent = "已拒绝。";
    } catch (error) {
      submit.disabled = false;
      reject.disabled = false;
      status.textContent = error.message || "拒绝失败。";
    }
  });
  card.append(header, message, form, status);
  $("message-stream").appendChild(card);
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function normalizeApprovalRequest(data = {}) {
  const id = data.id || data.approval_id || data.approvalId;
  return {
    ...data,
    id,
    message: data.message || data.question || data.prompt || "Agent 需要人工输入后继续。",
    fields: Array.isArray(data.fields) ? data.fields : [],
  };
}

function addApprovalRequestToDock(data = {}) {
  const approvalId = String(data.id || "");
  if (!approvalId) return;
  const existingIndex = activeApprovals.findIndex((approval) => String(approval.id) === approvalId);
  if (existingIndex >= 0) {
    activeApprovals[existingIndex] = { ...activeApprovals[existingIndex], ...data };
    const dock = $("approval-dock");
    const activeCard = dock?.querySelector(`[data-approval-id="${CSS.escape(approvalId)}"]`);
    if (activeCard && dock.contains(document.activeElement)) return;
  } else {
    activeApprovals.push(data);
    activeApprovalIndex = activeApprovals.length - 1;
    appendInlineApprovalNotice(data);
  }
  renderApprovalDock();
}

function appendInlineApprovalNotice(data = {}) {
  if (document.querySelector(`[data-approval-notice-id="${CSS.escape(String(data.id || ""))}"]`)) return;
  removeEmpty($("message-stream"));
  const notice = document.createElement("section");
  notice.className = "approval-inline-notice";
  notice.dataset.approvalNoticeId = String(data.id || "");
  const title = document.createElement("strong");
  title.textContent = "需要人工输入";
  const message = document.createElement("span");
  message.textContent = truncateText(data.message || "Agent 需要人工输入后继续。", 120);
  notice.append(title, message);
  $("message-stream").appendChild(notice);
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function clearApprovalDock() {
  activeApprovals = [];
  activeApprovalIndex = 0;
  renderApprovalDock();
}

function removeApprovalRequest(approvalId) {
  activeApprovals = activeApprovals.filter((approval) => String(approval.id) !== String(approvalId));
  activeApprovalIndex = Math.max(0, Math.min(activeApprovalIndex, activeApprovals.length - 1));
  renderApprovalDock();
}

function renderApprovalDock() {
  const dock = $("approval-dock");
  if (!dock) return;
  dock.innerHTML = "";
  dock.classList.toggle("hidden", !activeApprovals.length);
  if (!activeApprovals.length) return;

  activeApprovalIndex = Math.max(0, Math.min(activeApprovalIndex, activeApprovals.length - 1));
  const data = activeApprovals[activeApprovalIndex];
  const fields = normalizeApprovalFields(data);
  const card = document.createElement("section");
  card.className = "approval-card approval-card-docked";
  card.dataset.approvalId = String(data.id);

  const header = document.createElement("div");
  header.className = "approval-header";
  const title = document.createElement("div");
  const strong = document.createElement("strong");
  strong.textContent = "需要你补充信息";
  const meta = document.createElement("span");
  meta.textContent = data.timeout ? `${data.timeout}s 超时` : "等待输入";
  title.append(strong, meta);

  const nav = document.createElement("div");
  nav.className = "approval-nav";
  const prev = document.createElement("button");
  prev.type = "button";
  prev.className = "mini-button";
  prev.textContent = "上一页";
  const count = document.createElement("span");
  count.textContent = `${activeApprovalIndex + 1} / ${activeApprovals.length}`;
  const next = document.createElement("button");
  next.type = "button";
  next.className = "mini-button";
  next.textContent = "下一页";
  prev.disabled = activeApprovals.length <= 1;
  next.disabled = activeApprovals.length <= 1;
  prev.addEventListener("click", () => {
    activeApprovalIndex = (activeApprovalIndex - 1 + activeApprovals.length) % activeApprovals.length;
    renderApprovalDock();
  });
  next.addEventListener("click", () => {
    activeApprovalIndex = (activeApprovalIndex + 1) % activeApprovals.length;
    renderApprovalDock();
  });
  nav.append(prev, count, next);
  header.append(title, nav);

  const message = document.createElement("p");
  message.textContent = data.message || "Agent 需要人工确认后继续。";
  const form = document.createElement("form");
  form.className = "approval-form";
  for (const field of fields) form.appendChild(renderApprovalField(field));

  const actions = document.createElement("div");
  actions.className = "approval-actions";
  const reject = document.createElement("button");
  reject.type = "button";
  reject.className = "ghost-button";
  reject.textContent = "取消";
  const submit = document.createElement("button");
  submit.type = "submit";
  submit.className = "primary-button";
  submit.textContent = "提交并继续";
  actions.append(reject, submit);
  form.appendChild(actions);

  const status = document.createElement("div");
  status.className = "approval-status";
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    submit.disabled = true;
    reject.disabled = true;
    status.textContent = "正在提交...";
    try {
      await submitApprovalResponse(data.id, true, collectApprovalValues(form, fields));
      removeApprovalRequest(data.id);
    } catch (error) {
      submit.disabled = false;
      reject.disabled = false;
      status.textContent = error.message || "提交失败。";
    }
  });
  reject.addEventListener("click", async () => {
    submit.disabled = true;
    reject.disabled = true;
    status.textContent = "正在拒绝...";
    try {
      await submitApprovalResponse(data.id, false, {});
      removeApprovalRequest(data.id);
    } catch (error) {
      submit.disabled = false;
      reject.disabled = false;
      status.textContent = error.message || "拒绝失败。";
    }
  });
  card.append(header, message, form, status);
  dock.appendChild(card);
}

async function loadPendingApprovals() {
  if (!currentSessionId) return;
  try {
    const response = await apiFetch("/human/pending");
    if (!response.ok) return;
    const payload = await response.json();
    for (const approval of payload.approvals || []) {
      if (approval.session_id && currentSessionId && approval.session_id !== currentSessionId) continue;
      appendApprovalRequest(approval);
    }
  } catch (error) {
    console.warn("Failed to load pending approvals", error);
  }
}

function summarizeInlineArgs(args) {
  if (!args || typeof args !== "object") return "";
  if (args.command) return truncateText(String(args.command), 72);
  if (args.path) return truncateText(String(args.path), 72);
  if (args.file_path) return truncateText(String(args.file_path), 72);
  if (args.project_path) return truncateText(String(args.project_path), 72);
  if (args.prompt) return `prompt: ${truncateText(args.prompt, 56)}`;
  const keys = Object.keys(args).slice(0, 3);
  if (!keys.length) return "";
  return truncateText(keys.map((key) => `${key}: ${String(args[key])}`).join(", "), 72);
}

function parseToolContent(content) {
  if (!content) return null;
  if (typeof content === "object") return content;
  if (typeof content !== "string") return null;
  try {
    return JSON.parse(content);
  } catch {
    return null;
  }
}

async function handleTeamToolResult(toolName, rawContent) {
  if (toolName !== "create_agent_team") return;
  const payload = parseToolContent(rawContent);
  if (!payload?.success || !payload.team_id) return;
  selectedTeamId = payload.team_id;
  try {
    await loadTeams();
  } catch (error) {
    appendEvent("team:refresh-error", error.message || String(error), "error");
  }
  selectedTeamId = payload.team_id;
  updateTeamPickerVisibility();
  if ($("team")) $("team").value = selectedTeamId || "";
  appendEvent(
    "team:selected",
    {
      team_id: payload.team_id,
      name: payload.team?.name || payload.name || payload.team_id,
      message: "团队已保存，并已设为当前会话团队。",
    },
    "info",
  );
}

function normalizeProjectArtifact(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (raw.preview_url) {
    return {
      ...raw,
      name: raw.name || "生成的项目",
      template: raw.template || raw.mode || "project",
      file_count: raw.file_count || (Array.isArray(raw.files) ? raw.files.length : Object.keys(raw.files || {}).length),
      download_url: raw.download_url || (raw.artifact_id ? `/api/artifacts/${raw.artifact_id}/download.zip` : ""),
    };
  }
  if (raw.type !== "project_reveal") return null;
  if (raw.error) {
    appendEvent("artifact:error", raw, "error");
    return null;
  }
  const entry = raw.entry || "/index.html";
  const files = raw.files || {};
  const entryFile = files[entry] || files[`/${entry}`] || files["/index.html"];
  if (!entryFile?.url) return null;
  return {
    name: raw.name || "生成的项目",
    template: raw.template || raw.mode || "project",
    file_count: raw.file_count || Object.keys(files).length,
    preview_url: entryFile.url,
    download_url: raw.download_url || (raw.artifact_id ? `/api/artifacts/${raw.artifact_id}/download.zip` : ""),
    entry,
    files,
    path: raw.path,
    mode: raw.mode,
  };
}

function normalizeFileArtifact(raw) {
  if (!raw || typeof raw !== "object") return null;
  const candidate = raw.file && typeof raw.file === "object" ? raw.file : raw;
  if (candidate.error) {
    appendEvent("artifact:error", candidate, "error");
    return null;
  }
  const url = candidate.url || candidate.preview_url || candidate.s3_url;
  const key = candidate.key || candidate.s3_key;
  const path = candidate.path || candidate._meta?.path || "";
  const name =
    candidate.name ||
    candidate.filename ||
    (typeof path === "string" ? path.split(/[\\/]/).pop() : "") ||
    (typeof key === "string" ? key.split("/").pop() : "");
  const mimeType = candidate.mime_type || candidate.mimeType || candidate.content_type || "";
  const type = candidate.type || "";
  if (!url || !name) return null;
  if (type === "project_reveal" || candidate.files || candidate.preview_url) return null;
  const isFileReveal = type === "file_reveal" || Boolean(candidate._meta?.source) || Boolean(mimeType) || Boolean(key);
  if (!isFileReveal) return null;
  const absoluteUrl = new URL(url, window.location.origin).href;
  return {
    url: absoluteUrl,
    key,
    name,
    type,
    mime_type: mimeType,
    size: candidate.size || 0,
    description: candidate._meta?.description || candidate.description || "",
  };
}

function escapeRegExp(value) {
  return String(value).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function rewriteProjectHtmlAssets(html, artifact) {
  let rewritten = html;
  for (const [manifestPath, file] of Object.entries(artifact.files || {})) {
    const url = file?.url;
    if (!url) continue;
    const absoluteUrl = new URL(url, window.location.origin).href;
    const rel = manifestPath.replace(/^\/+/, "");
    const candidates = [manifestPath, rel, `./${rel}`].filter(Boolean);
    for (const candidate of candidates) {
      const pattern = new RegExp(`((?:src|href)\\s*=\\s*["'])${escapeRegExp(candidate)}(["'])`, "g");
      rewritten = rewritten.replace(pattern, `$1${absoluteUrl}$2`);
      const srcsetPattern = new RegExp(`(srcset\\s*=\\s*["'][^"']*)${escapeRegExp(candidate)}([^"']*["'])`, "g");
      rewritten = rewritten.replace(srcsetPattern, `$1${absoluteUrl}$2`);
      const cssPattern = new RegExp(`url\\((["']?)${escapeRegExp(candidate)}\\1\\)`, "g");
      rewritten = rewritten.replace(cssPattern, `url("${absoluteUrl}")`);
    }
  }
  const baseHref = new URL(artifact.preview_url, window.location.origin).href;
  if (!/<base\s/i.test(rewritten)) {
    rewritten = rewritten.replace(/<head([^>]*)>/i, `<head$1><base href="${baseHref}">`);
  }
  return rewritten;
}

const projectPreviewObjectUrls = new Set();

function revokeProjectPreviewObjectUrls() {
  for (const url of projectPreviewObjectUrls) URL.revokeObjectURL(url);
  projectPreviewObjectUrls.clear();
}

function projectFileMime(path, file) {
  if (file?.content_type) return file.content_type;
  if (path.endsWith(".css")) return "text/css;charset=utf-8";
  if (path.endsWith(".js") || path.endsWith(".mjs")) return "text/javascript;charset=utf-8";
  if (path.endsWith(".html") || path.endsWith(".htm")) return "text/html;charset=utf-8";
  return "text/plain;charset=utf-8";
}

function resolveProjectReference(sourcePath, reference) {
  const raw = String(reference || "").trim();
  if (!raw || /^(?:data:|blob:|https?:|\/\/|mailto:|javascript:|#|\/api\/upload\/file\/)/i.test(raw)) {
    return null;
  }
  const clean = raw.split("#", 1)[0].split("?", 1)[0];
  if (!clean) return null;
  const baseParts = sourcePath.replace(/^\/+/, "").split("/");
  baseParts.pop();
  const parts = [...baseParts, ...clean.split("/")];
  const normalized = [];
  for (const part of parts) {
    if (!part || part === ".") continue;
    if (part === "..") normalized.pop();
    else normalized.push(part);
  }
  return `/${normalized.join("/")}`;
}

function rewriteProjectTextReferences(text, sourcePath, urlByPath) {
  const replaceRef = (match, prefix, reference, suffix) => {
    const target = resolveProjectReference(sourcePath, reference);
    return target && urlByPath.get(target) ? `${prefix}${urlByPath.get(target)}${suffix}` : match;
  };
  let next = text.replace(/(\b(?:src|href)\s*=\s*["'])([^"']+)(["'])/gi, replaceRef);
  next = next.replace(/(@import\s*["'])([^"']+)(["'])/gi, replaceRef);
  next = next.replace(/url\(\s*(["']?)([^"')]+)\1\s*\)/gi, (match, quote, reference) => {
    const target = resolveProjectReference(sourcePath, reference);
    return target && urlByPath.get(target) ? `url(${quote}${urlByPath.get(target)}${quote})` : match;
  });
  return next;
}

async function buildProjectPreviewDocument(artifact) {
  const files = artifact.files || {};
  const urlByPath = new Map();
  const textEntries = [];

  for (const [path, file] of Object.entries(files)) {
    if (!file?.url) continue;
    const absoluteUrl = new URL(file.url, window.location.origin).href;
    if (file.is_binary) {
      urlByPath.set(path, absoluteUrl);
      continue;
    }
    const ext = path.split(".").pop()?.toLowerCase() || "";
    if (!["html", "htm", "css", "js", "mjs", "cjs"].includes(ext)) {
      urlByPath.set(path, absoluteUrl);
      continue;
    }
    const response = await fetch(absoluteUrl);
    if (!response.ok) throw new Error(`${path}: HTTP ${response.status}`);
    textEntries.push({ path, file, content: await response.text() });
  }

  // Build dependency URLs before rewriting HTML, matching the manifest-driven preview idea.
  for (const entry of textEntries.filter((item) => !item.path.match(/\.html?$/i))) {
    const rewritten = rewriteProjectTextReferences(entry.content, entry.path, urlByPath);
    const blob = new Blob([rewritten], { type: projectFileMime(entry.path, entry.file) });
    const objectUrl = URL.createObjectURL(blob);
    projectPreviewObjectUrls.add(objectUrl);
    urlByPath.set(entry.path, objectUrl);
  }

  const entryPath = artifact.entry || "/index.html";
  const entry =
    textEntries.find((item) => item.path === entryPath) ||
    textEntries.find((item) => item.path === "/index.html") ||
    textEntries.find((item) => item.path.match(/\.html?$/i));
  if (!entry) throw new Error("项目没有可预览的 HTML 入口");

  return rewriteProjectTextReferences(entry.content, entry.path, urlByPath);
}

function ensureProjectPreviewModal() {
  let modal = $("project-preview-modal");
  if (modal) return modal;
  modal = document.createElement("div");
  modal.id = "project-preview-modal";
  modal.className = "project-preview-modal hidden";
  modal.innerHTML = `
    <div class="project-preview-backdrop" data-close-project-preview></div>
    <section class="project-preview-shell" role="dialog" aria-modal="true" aria-labelledby="project-preview-title">
      <header>
        <div>
          <strong id="project-preview-title">项目预览</strong>
          <span id="project-preview-meta"></span>
        </div>
        <div class="project-preview-actions">
          <a id="project-preview-open" target="_blank" rel="noopener">打开入口文件</a>
          <button type="button" data-close-project-preview>关闭</button>
        </div>
      </header>
      <iframe id="project-preview-frame" title="项目预览" sandbox="allow-scripts allow-forms allow-popups allow-modals"></iframe>
    </section>
  `;
  modal.addEventListener("click", (event) => {
    if (event.target.closest("[data-close-project-preview]")) closeProjectPreviewModal();
  });
  document.body.appendChild(modal);
  return modal;
}

function closeProjectPreviewModal() {
  const modal = $("project-preview-modal");
  if (!modal) return;
  const frame = $("project-preview-frame");
  if (frame) {
    frame.removeAttribute("srcdoc");
    frame.removeAttribute("src");
  }
  modal.classList.add("hidden");
  revokeProjectPreviewObjectUrls();
}

async function openProjectPreview(artifact) {
  const modal = ensureProjectPreviewModal();
  const frame = $("project-preview-frame");
  const title = $("project-preview-title");
  const meta = $("project-preview-meta");
  const open = $("project-preview-open");
  title.textContent = artifact.name || "项目预览";
  meta.textContent = `${artifact.template || "project"} - ${artifact.file_count || 0} 个文件`;
  open.href = artifact.preview_url;
  frame.srcdoc = "<!doctype html><meta charset=\"utf-8\"><body style=\"font-family:sans-serif;padding:24px\">正在准备项目预览...</body>";
  modal.classList.remove("hidden");

  try {
    const files = artifact.files || {};
    const hasManifestUrls =
      files &&
      !Array.isArray(files) &&
      Object.values(files).some((file) => file && typeof file === "object" && file.url);
    if (hasManifestUrls) {
      const documentHtml = await buildProjectPreviewDocument(artifact);
      frame.srcdoc = documentHtml;
    } else {
      frame.removeAttribute("srcdoc");
      frame.src = artifact.preview_url;
    }
  } catch (error) {
    appendEvent("artifact:preview", { error: String(error) }, "error");
    frame.srcdoc = `<!doctype html><meta charset="utf-8"><body style="font-family:sans-serif;padding:24px"><h3>项目预览失败</h3><pre>${escapeHtml(String(error))}</pre></body>`;
  }
}

function appendArtifactCard(artifact) {
  const normalized = normalizeProjectArtifact(artifact);
  if (!normalized?.preview_url) return;
  removeEmpty($("message-stream"));
  const card = document.createElement("div");
  card.className = "artifact-card";
  const title = document.createElement("strong");
  title.textContent = normalized.name || "生成的项目";
  const meta = document.createElement("span");
  meta.textContent = `${normalized.template || "project"} - ${normalized.file_count || 0} 个文件`;
  const link = document.createElement("a");
  link.href = normalized.preview_url;
  link.textContent = "预览项目";
  link.addEventListener("click", (event) => {
    event.preventDefault();
    openProjectPreview(normalized);
  });
  const rawLink = document.createElement("a");
  rawLink.href = normalized.preview_url;
  rawLink.target = "_blank";
  rawLink.rel = "noopener";
  rawLink.textContent = "打开入口文件";
  card.append(title, meta, link, rawLink);
  if (normalized.download_url) {
    const downloadLink = document.createElement("a");
    downloadLink.href = normalized.download_url;
    downloadLink.target = "_blank";
    downloadLink.rel = "noopener";
    downloadLink.textContent = "下载 ZIP";
    card.appendChild(downloadLink);
  }
  $("message-stream").appendChild(card);
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function appendFileArtifactCard(artifact) {
  const normalized = normalizeFileArtifact(artifact);
  if (!normalized?.url) return;
  removeEmpty($("message-stream"));
  const card = document.createElement("div");
  card.className = "artifact-card file-artifact-card";

  const title = document.createElement("strong");
  title.textContent = normalized.name || "生成的文件";

  const meta = document.createElement("span");
  const label = normalized.mime_type || normalized.type || "file";
  meta.textContent = normalized.description ? `${label} - ${normalized.description}` : label;

  const url = new URL(normalized.url, window.location.origin).href;
  const isImage = normalized.type === "image" || normalized.mime_type.startsWith("image/");
  if (isImage) {
    const imageLink = document.createElement("a");
    imageLink.href = url;
    imageLink.target = "_blank";
    imageLink.rel = "noopener";
    const image = document.createElement("img");
    image.src = url;
    image.alt = normalized.name || "generated image";
    image.loading = "lazy";
    imageLink.appendChild(image);
    card.appendChild(imageLink);
  }

  const link = document.createElement("a");
  link.href = url;
  link.target = "_blank";
  link.rel = "noopener";
  link.textContent = isImage ? "打开图片" : "打开文件";

  card.append(title, meta, link);
  $("message-stream").appendChild(card);
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function todoStatusLabel(todos) {
  const total = todos.length;
  const completed = todos.filter((todo) => todo.status === "completed").length;
  return `${completed}/${total} 已完成`;
}

function todoKey(todo) {
  return String(todo.id || todo.content || todo.activeForm || "").trim().toLowerCase();
}

function normalizeTodo(todo, index) {
  const content = todo.content || todo.activeForm || `Task ${index + 1}`;
  return {
    ...todo,
    id: todo.id || todoKey({ ...todo, content }) || `todo-${index}`,
    content,
    activeForm: todo.activeForm || content,
    status: todo.status || "pending",
  };
}

function mergeTodos(incoming) {
  const merged = [...currentTodos];
  const indexByKey = new Map(merged.map((todo, index) => [todoKey(todo), index]));
  incoming.map(normalizeTodo).forEach((todo) => {
    const key = todoKey(todo);
    if (key && indexByKey.has(key)) {
      const index = indexByKey.get(key);
      merged[index] = { ...merged[index], ...todo };
      return;
    }
    indexByKey.set(key, merged.length);
    merged.push(todo);
  });
  currentTodos = merged;
  return currentTodos;
}

function truncateText(value, maxLength = 84) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  if (text.length <= maxLength) return text;
  return `${text.slice(0, maxLength - 1)}...`;
}

function appendSubTodoEvent(data) {
  const todos = Array.isArray(data.todos) ? data.todos.map(normalizeTodo) : [];
  if (!todos.length) return;
  const completed = todos.filter((todo) => todo.status === "completed").length;
  const running = todos.find((todo) => todo.status === "in_progress") || todos.find((todo) => todo.status !== "completed");
  const label = running ? truncateText(running.activeForm || running.content || "子任务执行中", 42) : "子任务已完成";
  appendInlineActivity(
    "todo:subtask",
    {
      status: `子任务进度 ${completed}/${todos.length} - ${label}`,
      name: data.agent_id || "subtask",
    },
    completed === todos.length ? "completed" : "running",
  );
}

function appendTodoPanel(data) {
  const incoming = Array.isArray(data.todos) ? data.todos : [];
  if (!incoming.length && !currentTodos.length) return;
  const todos = incoming.length ? mergeTodos(incoming) : currentTodos;
  removeEmpty($("message-stream"));
  if (!currentTodoNode) {
    currentTodoNode = document.createElement("section");
    currentTodoNode.className = "todo-panel";
    $("message-stream").appendChild(currentTodoNode);
  }
  const completed = todos.filter((todo) => todo.status === "completed").length;
  const percent = Math.round((completed / todos.length) * 100);
  currentTodoNode.innerHTML = `
    <div class="todo-header">
      <strong>${escapeHtml(todoStatusLabel(todos))}</strong>
      <span><i style="width:${percent}%"></i>${percent}%</span>
    </div>
    <div class="todo-list">
      ${todos
        .map((todo) => {
          const status = todo.status || "pending";
          const icon = status === "completed" ? "OK" : status === "in_progress" ? "..." : "o";
          const text = todo.content || todo.activeForm || "Task";
          return `<div class="todo-row ${escapeHtml(status)}" title="${escapeHtml(text)}"><b>${icon}</b><span>${escapeHtml(truncateText(text, 120))}</span></div>`;
        })
        .join("")}
    </div>
  `;
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function todoStatusLabel(todos) {
  const total = todos.length;
  const completed = todos.filter((todo) => todo.status === "completed").length;
  return `${completed}/${total} 已完成`;
}

function normalizeTodo(todo, index) {
  const content = todo.content || todo.activeForm || `任务 ${index + 1}`;
  return {
    ...todo,
    id: todo.id || todoKey({ ...todo, content }) || `todo-${index}`,
    content,
    activeForm: todo.activeForm || content,
    status: todo.status || "pending",
  };
}

function mergeTodos(incoming) {
  const merged = [...currentTodos];
  const indexByKey = new Map(merged.map((todo, index) => [todoKey(todo), index]));
  incoming.map(normalizeTodo).forEach((todo) => {
    const key = todoKey(todo);
    if (key && indexByKey.has(key)) {
      const index = indexByKey.get(key);
      merged[index] = { ...merged[index], ...todo };
      return;
    }
    indexByKey.set(key, merged.length);
    merged.push(todo);
  });
  currentTodos = merged;
  return currentTodos;
}

function truncateText(value, maxLength = 84) {
  const text = String(value || "").replace(/\s+/g, " ").trim();
  if (text.length <= maxLength) return text;
  return `${text.slice(0, maxLength - 1)}...`;
}

function appendSubTodoEvent(data) {
  const todos = Array.isArray(data.todos) ? data.todos.map(normalizeTodo) : [];
  if (!todos.length) return;
  const completed = todos.filter((todo) => todo.status === "completed").length;
  const running = todos.find((todo) => todo.status === "in_progress") || todos.find((todo) => todo.status !== "completed");
  const label = running ? truncateText(running.activeForm || running.content || "子任务执行中", 42) : "子任务已完成";
  appendInlineActivity(
    "todo:subtask",
    {
      status: `子任务进度 ${completed}/${todos.length} - ${label}`,
      name: data.agent_id || "subtask",
    },
    completed === todos.length ? "completed" : "running",
  );
}

function completeCurrentTodos(finalStatus = "completed") {
  if (!currentTodos.length) return;
  const status = finalStatus === "cancelled" ? "cancelled" : finalStatus === "failed" ? "cancelled" : "completed";
  currentTodos = currentTodos.map((todo) => ({
    ...todo,
    status: todo.status === "completed" ? "completed" : status,
  }));
  appendTodoPanel({ todos: currentTodos });
}

function appendTodoPanel(data) {
  const incoming = Array.isArray(data.todos) ? data.todos : [];
  if (!incoming.length && !currentTodos.length) return;
  const todos = incoming.length ? mergeTodos(incoming) : currentTodos;
  removeEmpty($("message-stream"));
  if (!currentTodoNode) {
    currentTodoNode = document.createElement("section");
    currentTodoNode.className = "todo-panel";
    $("message-stream").appendChild(currentTodoNode);
  }
  if (activityStatusNode && currentTodoNode.nextElementSibling !== activityStatusNode) {
    $("message-stream").insertBefore(currentTodoNode, activityStatusNode);
  } else if (currentTodoNode.parentElement !== $("message-stream")) {
    $("message-stream").insertBefore(currentTodoNode, $("message-stream").firstChild);
  }
  const completed = todos.filter((todo) => todo.status === "completed").length;
  const percent = Math.round((completed / todos.length) * 100);
  currentTodoNode.innerHTML = `
    <div class="todo-header">
      <strong>${escapeHtml(todoStatusLabel(todos))}</strong>
      <span><i style="width:${percent}%"></i>${percent}%</span>
    </div>
    <div class="todo-list">
      ${todos
        .map((todo) => {
          const status = todo.status || "pending";
          const icon = status === "completed" ? "OK" : status === "in_progress" ? "..." : "o";
          const text = todo.content || todo.activeForm || "任务";
          return `<div class="todo-row ${escapeHtml(status)}" title="${escapeHtml(text)}"><b>${icon}</b><span>${escapeHtml(truncateText(text, 96))}</span></div>`;
        })
        .join("")}
    </div>
  `;
  $("message-stream").scrollTop = $("message-stream").scrollHeight;
}

function appendEvent(type, data, tone = "neutral") {
  removeEmpty($("event-log"));
  const item = document.createElement("div");
  item.className = `event-item ${tone}`;
  const title = document.createElement("div");
  title.className = "event-title";
  title.textContent = type;
  const body = document.createElement("pre");
  body.textContent = truncateEventText(typeof data === "string" ? data : safeJsonStringify(data));
  item.append(title, body);
  $("event-log").appendChild(item);
  $("event-log").scrollTop = $("event-log").scrollHeight;
}

function safeJsonStringify(value) {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function truncateEventText(value) {
  const text = String(value || "");
  if (text.length <= EVENT_RENDER_TEXT_LIMIT) return text;
  return `${text.slice(0, EVENT_RENDER_TEXT_LIMIT)}\n\n... 已截断 ${text.length - EVENT_RENDER_TEXT_LIMIT} 个字符，避免历史事件阻塞页面。`;
}

function updateToolTimeline(event, data) {
  if (!event.startsWith("tool:")) return;
  const timeline = runtimeSnapshot?.tool_timeline || [];
  const item = {
    event,
    name: data.name || data.tool || "unknown",
    status: event === "tool:start" ? "running" : event === "tool:error" ? "failed" : "completed",
    created_at: new Date().toISOString(),
    data,
  };
  const previous = timeline.find((entry) => entry.name === item.name && entry.status === "running");
  if (previous && item.status !== "running") Object.assign(previous, item);
  else timeline.push(item);
  if (!runtimeSnapshot) runtimeSnapshot = { tool_timeline: timeline };
  renderRuntimePanels(runtimeSnapshot);
}

function renderTimeline(snapshot) {
  const container = $("tool-timeline");
  const items = snapshot?.tool_timeline || [];
  $("timeline-count").textContent = String(items.length);
  container.innerHTML = "";
  if (!items.length) {
    container.innerHTML = '<div class="empty-state compact">还没有工具调用。</div>';
    return;
  }
  for (const item of items) {
    const node = document.createElement("div");
    node.className = `timeline-item ${item.status}`;
    node.innerHTML = `<span class="timeline-dot"></span><div><strong>${escapeHtml(item.name)}</strong><small>${escapeHtml(item.status)} - ${escapeHtml(formatTime(item.created_at))}</small></div>`;
    container.appendChild(node);
  }
}

function renderDiagnosticText(container, lines) {
  container.innerHTML = "";
  for (const line of lines) {
    const node = document.createElement("div");
    node.className = "diagnostic-line";
    node.textContent = line;
    container.appendChild(node);
  }
}

function setBadge(id, text, tone = "muted") {
  const node = $(id);
  node.textContent = text;
  node.className = `state-badge ${tone}`;
}

function renderRuntimePanels(snapshot) {
  $("runtime-mode-view").textContent = snapshot?.runtime_mode || "local";
  renderTimeline(snapshot);
  const checkpoint = snapshot?.checkpoint;
  setBadge("checkpoint-status", checkpoint ? checkpoint.backend : "unknown", checkpoint?.observed ? "ok" : "muted");
  const store = snapshot?.store;
  renderDiagnosticText(
    $("checkpoint-panel"),
    checkpoint
      ? [
          `thread: ${shortId(checkpoint.thread_id)}`,
          `mongo: ${checkpoint.mongo_connected ? "connected" : "unavailable"}`,
          `checkpoint: ${checkpoint.checkpoint_count}`,
          `store: ${store?.store_count || 0}`,
          checkpoint.note,
        ]
      : ["waiting for runtime data"],
  );
  const skills = snapshot?.skills;
  setBadge("skills-status", skills ? `${skills.count} loaded` : "unknown", skills?.count ? "ok" : "muted");
  renderDiagnosticText(
    $("skills-panel"),
    skills
      ? [`enabled: ${skills.enabled ? "yes" : "no"}`, skills.count ? skills.loaded.join(", ") : "no loaded skills", `status: ${skills.status}`]
      : ["waiting for runtime data"],
  );
  const memory = snapshot?.memory;
  setBadge(
    "memory-status",
    memory ? `${memory.stored_count || 0} stored` : "unknown",
    memory?.enabled && memory?.status === "ready" ? "ok" : "muted",
  );
  renderDiagnosticText(
    $("memory-panel"),
    memory
      ? [
          `status: ${memory.status || "unknown"}`,
          `backend: ${memory.backend || "none"}`,
          `stored: ${memory.stored_count || 0}`,
          `manual / auto: ${memory.manual_count || 0} / ${memory.auto_count || 0}`,
          `types: ${Object.entries(memory.by_type || {}).map(([key, value]) => `${key}=${value}`).join(", ") || "none"}`,
          `embedding: ${memory.embedding ? "enabled" : "text-only"}`,
          ...(memory.notes || []),
        ]
      : ["waiting for runtime data"],
  );
  const mcp = snapshot?.mcp;
  renderDiagnosticText(
    $("mcp-panel"),
    mcp
      ? [
          `MCP: ${mcp.status || "unknown"}`,
          `enabled: ${mcp.enabled ? "yes" : "no"}`,
          `tools: ${mcp.tool_count || 0}`,
          `tool names: ${(mcp.tool_names || []).length ? mcp.tool_names.join(", ") : "none"}`,
          `servers: ${(mcp.servers || []).length ? mcp.servers.join(", ") : "none"}`,
          `sandbox MCP: ${(mcp.sandbox_servers || []).length ? mcp.sandbox_servers.join(", ") : "none"}`,
          ...(mcp.errors || []).map((error) => `error: ${error}`),
        ]
      : ["waiting for runtime data"],
  );
  const sandbox = snapshot?.sandbox;
  renderDiagnosticText($("sandbox-panel"), [
    `Sandbox: ${sandbox?.status || "unknown"}`,
    `platform: ${sandbox?.platform || "n/a"}`,
    `active: ${sandbox?.active ? "yes" : "no"}`,
    `commands: ${sandbox?.command_enabled ? "enabled" : "disabled"}`,
    sandbox?.command_timeout_seconds ? `timeout: ${sandbox.command_timeout_seconds}s` : "timeout: n/a",
    sandbox?.allowed_commands ? `allowlist: ${sandbox.allowed_commands}` : "allowlist: n/a",
    sandbox?.work_dir ? `work_dir: ${sandbox.work_dir}` : "work_dir: n/a",
  ]);
}

function formatTime(value) {
  return value ? new Date(value).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "--";
}

function parseSSE(raw) {
  const event = { event: "message", data: {}, id: null };
  for (const line of raw.split("\n")) {
    if (line.startsWith("id:")) event.id = line.slice(3).trim() || null;
    if (line.startsWith("event:")) event.event = line.slice(6).trim();
    if (line.startsWith("data:")) {
      const text = line.slice(5).trim();
      try {
        event.data = JSON.parse(text);
      } catch {
        event.data = text;
      }
    }
  }
  return event;
}

function handleStreamEvent(streamEvent) {
  if (streamEvent.id) {
    if (renderedRunEventIds.has(streamEvent.id)) return;
    renderedRunEventIds.add(streamEvent.id);
  }
  const data = streamEvent.data || {};
  if (streamEvent.event === "metadata") {
    currentSessionId = data.session_id || currentSessionId;
    currentRunId = data.run_id || currentRunId;
    updateRuntimeViews();
    appendEvent("metadata", data, "info");
  } else if (streamEvent.event === "task:status") {
    setStatus(data.status || "running");
    appendEvent("task:status", data, "info");
    if (data.status === "recovering" || data.resumed_from_run_id) {
      appendInlineActivity(
        "task:status",
        {
          status: `恢复 ${shortId(data.resumed_from_run_id || data.run_id)} 的任务`,
        },
        data.status === "recovering" ? "running" : "completed",
      );
    }
    if (String(data.status || "").startsWith("mcp:")) {
      appendInlineActivity("task:status", data, data.status === "mcp:loaded" ? "completed" : "running");
      if (!runtimeSnapshot) runtimeSnapshot = {};
      runtimeSnapshot.mcp = {
        ...(runtimeSnapshot.mcp || {}),
        enabled: true,
        loaded: data.status === "mcp:loaded",
        status: data.status === "mcp:loaded" ? "loaded" : "configured",
        tool_count: data.tool_count || 0,
        tool_names: data.tool_names || [],
        servers: data.servers || [],
        sandbox_servers: data.sandbox_servers || [],
        errors: data.errors || [],
      };
      renderRuntimePanels(runtimeSnapshot);
    }
  } else if (streamEvent.event === "todo:updated") {
    if (Number(data.depth || 0) > 0) appendSubTodoEvent(data);
    else appendTodoPanel(data);
    appendEvent("todo:updated", data, "info");
  } else if (streamEvent.event === "approval_required") {
    currentAssistantNode = null;
    appendApprovalRequest(data);
    appendEvent("approval_required", data, "info");
  } else if (streamEvent.event === "message:chunk" || streamEvent.event === "message:delta") {
    const chunk = data.content ?? data.delta ?? "";
    if (!String(chunk)) return;
    if (!currentAssistantNode && !String(chunk).trim()) return;
    if (!currentAssistantNode) {
      currentAssistantNode = appendMessage("assistant", "");
      currentAssistantNode.dataset.rawContent = "";
    }
    currentAssistantNode.dataset.rawContent = `${currentAssistantNode.dataset.rawContent || ""}${chunk}`;
    renderMessageContent(currentAssistantNode, currentAssistantNode.dataset.rawContent);
  } else if (streamEvent.event.startsWith("tool:")) {
    updateToolTimeline(streamEvent.event, data);
    if (streamEvent.event === "tool:start" && data.name === "ask_human") {
      setTimeout(() => loadPendingApprovals(), 250);
    }
    appendInlineActivity(
      streamEvent.event,
      data,
      streamEvent.event === "tool:error"
        ? "failed"
        : streamEvent.event === "tool:result"
        ? "completed"
        : "running",
    );
    if (streamEvent.event === "tool:result") {
      const toolContent = data.result ?? data.content;
      const parsedToolContent = parseToolContent(toolContent);
      appendArtifactCard(parsedToolContent);
      appendFileArtifactCard(parsedToolContent);
      void handleTeamToolResult(data.name, toolContent);
    }
    appendEvent(streamEvent.event, data, "tool");
  } else if (streamEvent.event.startsWith("sandbox:")) {
    appendInlineActivity(streamEvent.event, data, streamEvent.event === "sandbox:error" ? "failed" : "completed");
    appendEvent(streamEvent.event, data, "info");
    if (!runtimeSnapshot) runtimeSnapshot = {};
    runtimeSnapshot.sandbox = {
      ...(runtimeSnapshot.sandbox || {}),
      active: streamEvent.event === "sandbox:ready",
      status: streamEvent.event,
      platform: data.platform || data.backend || "unknown",
      isolation: data.isolation,
      work_dir: data.work_dir,
    };
    renderRuntimePanels(runtimeSnapshot);
  } else if (streamEvent.event === "error") {
    setStatus("failed");
    completeCurrentTodos("failed");
    appendEvent("error", data, "error");
    loadSessions();
  } else if (streamEvent.event === "task:cancelled") {
    setStatus("cancelled");
    completeCurrentTodos("cancelled");
    appendEvent("cancelled", data, "error");
    loadSessions();
  } else if (streamEvent.event === "done") {
    setStatus(data.status || "completed");
    completeCurrentTodos(data.status || "completed");
    appendEvent("done", data, "success");
    loadSessions();
  } else appendEvent(streamEvent.event, data);
}

async function readSSE(response, signal) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (!signal.aborted) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const parts = buffer.split("\n\n");
    buffer = parts.pop() || "";
    for (const part of parts) {
      if (part.trim() && !part.startsWith(":")) handleStreamEvent(parseSSE(part));
    }
  }
}

function stopRunEventSync() {
  if (runEventSyncTimer) {
    clearInterval(runEventSyncTimer);
    runEventSyncTimer = null;
  }
}

async function syncRunEvents(sessionId, runId) {
  if (currentSessionId !== sessionId || currentRunId !== runId) return;
  const response = await apiFetch(`/api/chat/runs/${runId}/events?limit=1000`);
  if (!response.ok || currentSessionId !== sessionId || currentRunId !== runId) return;
  const payload = await response.json();
  for (const item of payload.events || []) {
    let data = item.data_json;
    try {
      data = JSON.parse(data);
    } catch {}
    handleStreamEvent({ event: item.event_type, data, id: item.id || null });
  }
}

async function subscribeRun(sessionId, runId) {
  if (currentStreamAbort) currentStreamAbort.abort();
  stopRunEventSync();
  renderedRunEventIds.clear();
  currentStreamAbort = new AbortController();
  const signal = currentStreamAbort.signal;
  const sync = () => {
    void syncRunEvents(sessionId, runId).catch((error) => console.warn("run event sync failed", error));
  };
  sync();
  runEventSyncTimer = setInterval(sync, 1200);
  try {
    const response = await apiFetch(
      `/api/chat/sessions/${sessionId}/stream?run_id=${encodeURIComponent(runId)}`,
      { signal },
    );
    if (!response.ok || !response.body) throw new Error("无法订阅运行事件。");
    await loadPendingApprovals();
    await readSSE(response, signal);
  } finally {
    stopRunEventSync();
    await syncRunEvents(sessionId, runId).catch(() => {});
    if (currentSessionId === sessionId && currentRunId === runId) await loadRuntime(runId);
  }
}

function escapeHtml(value) {
  return String(value).replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function on(id, eventName, handler) {
  const node = $(id);
  if (!node) {
    console.warn(`Missing DOM node: #${id}`);
    return;
  }
  node.addEventListener(eventName, handler);
}

function togglePanel(panelId, triggerId, openText, closedText) {
  const panel = $(panelId);
  const trigger = $(triggerId);
  if (!panel) return;
  const willOpen = panel.classList.contains("hidden");
  panel.classList.toggle("hidden", !willOpen);
  if (trigger) {
    trigger.textContent = willOpen ? openText : closedText;
  }
}

function selectProject(projectId) {
  selectedProjectId = projectId;
  currentSessionId = null;
  currentRunId = null;
  resetWorkspace();
  renderProjects(projectsCache);
  void loadSessions();
}

function renderProjects(projects) {
  const list = $("project-list");
  if (!list) return;
  list.innerHTML = "";

  const all = document.createElement("li");
  all.className = `project-item ${selectedProjectId === null ? "active" : ""}`;
  all.innerHTML = '<button type="button" class="project-open-button"><span>全部会话</span><small>全部</small></button>';
  all.querySelector("button").addEventListener("click", () => {
    selectProject(null);
  });
  list.appendChild(all);

  const favorites = document.createElement("li");
  favorites.className = `project-item ${selectedProjectId === "favorites" ? "active" : ""}`;
  favorites.innerHTML = '<button type="button" class="project-open-button"><span>收藏会话</span><small>收藏</small></button>';
  favorites.querySelector("button").addEventListener("click", () => selectProject("favorites"));
  list.appendChild(favorites);

  for (const project of projects) {
    const item = document.createElement("li");
    item.className = `project-item ${project.id === selectedProjectId ? "active" : ""}`;
    item.innerHTML = `<button type="button" class="project-open-button"><span>${escapeHtml(project.icon || "Folder")} ${escapeHtml(project.name)}</span><small>项目</small></button><button type="button" class="project-delete-button" title="删除项目">×</button>`;
    item.querySelector(".project-open-button").addEventListener("click", () => {
      selectProject(project.id);
    });
    item.querySelector(".project-delete-button").addEventListener("click", (event) => {
      event.stopPropagation();
      void deleteProject(project.id);
    });
    list.appendChild(item);
  }
}

async function loadProjects() {
  const response = await apiFetch("/api/projects");
  if (!response.ok) return;
  projectsCache = await response.json();
  renderProjects(projectsCache);
}

async function createProject() {
  const name = window.prompt("请输入项目名称");
  if (!name || !name.trim()) return;
  const response = await apiFetch("/api/projects", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: name.trim(), icon: "Folder" }),
  });
  if (!response.ok) {
    alert((await response.text().catch(() => "")) || "创建项目失败");
    return;
  }
  const project = await response.json();
  projectsCache.push(project);
  selectedProjectId = project.id;
  renderProjects(projectsCache);
  await loadSessions();
  resetWorkspace();
}

async function deleteProject(projectId) {
  const project = projectsCache.find((item) => item.id === projectId);
  if (!project) return;
  const deleteSessions = window.confirm(`删除项目“${project.name}”时，同时删除其中的会话吗？\n\n确定：删除项目和会话\n取消：保留会话并移到未分类`);
  const response = await apiFetch(`/api/projects/${encodeURIComponent(projectId)}?delete_sessions=${deleteSessions}`, { method: "DELETE" });
  if (!response.ok) {
    alert((await response.text().catch(() => "")) || "删除项目失败");
    return;
  }
  projectsCache = projectsCache.filter((item) => item.id !== projectId);
  if (selectedProjectId === projectId) selectedProjectId = null;
  renderProjects(projectsCache);
  await loadSessions();
  if (currentSessionId && deleteSessions && !sessionsCache.some((item) => item.id === currentSessionId)) resetWorkspace();
}

function renderSessions(sessions) {
  $("session-list").innerHTML = "";
  $("session-count").textContent = String(sessions.length);
  if (!sessions.length) {
    $("session-list").innerHTML = '<li class="session-empty">还没有会话。</li>';
    return;
  }
  for (const session of sessions) {
    const item = document.createElement("li");
    item.className = `session-item ${session.id === currentSessionId ? "active" : ""}`;
    const openButton = document.createElement("button");
    openButton.type = "button";
    openButton.className = "session-open-button";
    openButton.innerHTML = `<strong>${escapeHtml(session.title)}</strong>`;
    openButton.addEventListener("click", () => openSession(session.id));
    const moveButton = document.createElement("button");
    moveButton.type = "button";
    moveButton.className = "list-delete-button session-move-button";
    moveButton.textContent = "▣";
    moveButton.title = "移动到项目";
    moveButton.setAttribute("aria-label", `移动会话 ${session.title || session.id} 到项目`);
    moveButton.addEventListener("click", (event) => {
      event.stopPropagation();
      void moveSessionToProject(session.id);
    });
    const favoriteButton = document.createElement("button");
    const isFavorite = session.metadata?.is_favorite === true;
    favoriteButton.type = "button";
    favoriteButton.className = `list-delete-button session-favorite-button ${isFavorite ? "active" : ""}`;
    favoriteButton.textContent = isFavorite ? "★" : "☆";
    favoriteButton.title = isFavorite ? "取消收藏" : "收藏会话";
    favoriteButton.setAttribute("aria-label", `${isFavorite ? "取消收藏" : "收藏"}会话 ${session.title || session.id}`);
    favoriteButton.addEventListener("click", (event) => {
      event.stopPropagation();
      void setSessionFavorite(session.id, !isFavorite);
    });
    const deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.className = "list-delete-button session-delete-button";
    deleteButton.textContent = "×";
    deleteButton.title = "删除会话";
    deleteButton.setAttribute("aria-label", `删除会话 ${session.title || session.id}`);
    deleteButton.addEventListener("click", (event) => {
      event.stopPropagation();
      void deleteSession(session.id);
    });
    item.append(openButton, favoriteButton, moveButton, deleteButton);
    $("session-list").appendChild(item);
  }
}

async function setSessionFavorite(sessionId, isFavorite) {
  const response = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/favorite`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ is_favorite: isFavorite }),
  });
  if (!response.ok) {
    alert((await response.text().catch(() => "")) || "更新收藏失败");
    return;
  }
  await loadSessions();
}

async function moveSessionToProject(sessionId) {
  const choices = projectsCache.map((project, index) => `${index + 1}. ${project.name}`).join("\n");
  const answer = window.prompt(`输入项目编号以移动会话，输入 0 移至未分类：\n${choices || "\n当前没有项目"}`, "0");
  if (answer === null) return;
  const index = Number.parseInt(answer, 10);
  if (!Number.isInteger(index) || index < 0 || index > projectsCache.length) {
    alert("请输入有效项目编号。");
    return;
  }
  const projectId = index === 0 ? null : projectsCache[index - 1].id;
  const response = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}/project`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ project_id: projectId }),
  });
  if (!response.ok) {
    alert((await response.text().catch(() => "")) || "移动会话失败");
    return;
  }
  if (currentSessionId === sessionId) selectedProjectId = projectId;
  await loadSessions();
  renderProjects(projectsCache);
}

async function deleteSession(sessionId) {
  const session = sessionsCache.find((item) => item.id === sessionId);
  const label = session?.title || sessionId;
  if (!window.confirm(`确认删除会话“${label}”？该会话的消息、运行记录和事件日志都会被删除。`)) return false;
  const response = await apiFetch(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
  if (!response.ok) {
    const message = await response.text().catch(() => "");
    alert(message || `删除会话失败: HTTP ${response.status}`);
    return false;
  }
  sessionsCache = sessionsCache.filter((item) => item.id !== sessionId);
  if (currentSessionId === sessionId) {
    resetWorkspace();
  } else {
    renderSessions(sessionsCache);
  }
  await loadSessions();
  appendEvent("session:deleted", { session_id: sessionId, title: label }, "success");
  return true;
}

async function loadAgents() {
  const response = await apiFetch("/api/agents");
  const agents = await response.json();
  $("agent").innerHTML = "";
  for (const agent of agents) {
    agentLabels[agent.id] = agent.name || agent.id;
    const option = document.createElement("option");
    option.value = agent.id;
    option.textContent = agent.name || agent.id;
    $("agent").appendChild(option);
  }
  $("active-agent-label").textContent = agentLabels[$("agent").value] || "Fast Agent";
  updateTeamSelectorVisibility();
}

async function loadTeams() {
  const response = await apiFetch("/api/teams");
  if (!response.ok) return;
  const payload = await response.json();
  teamsCache = payload.teams || [];
  if (selectedTeamId && !teamsCache.some((team) => team.id === selectedTeamId)) selectedTeamId = null;
  const select = $("team");
  if (select) {
    select.innerHTML = '<option value="">未选择团队</option>';
    for (const team of teamsCache) {
      const option = document.createElement("option");
      option.value = team.id;
      option.textContent = `${team.name || team.id} (${(team.members || []).filter((m) => m.enabled !== false).length})`;
      select.appendChild(option);
    }
    select.value = selectedTeamId || "";
  }
  updateTeamSelectorVisibility();
  renderTeamPickerList();
}

function updateTeamSelectorVisibility() {
  const field = $("team-select-field");
  if (!field) return;
  const isTeamAgent = $("agent")?.value === "team";
  field.classList.toggle("hidden", !isTeamAgent);
  field.style.display = isTeamAgent ? "" : "none";
  const select = $("team");
  if (select) select.value = selectedTeamId || "";
  updateTeamPickerVisibility();
}

function ensureTeamPickerUi() {
  const field = $("team-select-field");
  let button = $("team-picker-button");
  if (!button) {
    button = document.createElement("button");
    button.id = "team-picker-button";
    button.className = "ghost-button team-picker-button";
    button.type = "button";
    button.textContent = "团队：自动";
  }
  if (field) {
    field.innerHTML = '<span>团队</span>';
    field.appendChild(button);
  }
  if (!button.dataset.boundTeamPicker) {
    button.addEventListener("click", showTeamPicker);
    button.dataset.boundTeamPicker = "true";
  }
  if (!$("team-picker-modal")) {
    const modal = document.createElement("div");
    modal.id = "team-picker-modal";
    modal.className = "team-picker-modal hidden";
    modal.setAttribute("aria-hidden", "true");
    modal.innerHTML = `
      <div class="team-picker-backdrop" data-close-team-picker></div>
      <section class="team-picker-card" role="dialog" aria-modal="true" aria-labelledby="team-picker-title">
        <header>
          <div><p class="eyebrow">Team Agent</p><h2 id="team-picker-title">选择团队</h2></div>
          <button id="close-team-picker" class="mini-button" type="button">关闭</button>
        </header>
        <p class="team-picker-note">选择一个已保存团队复用；不选择时，Team Agent 会按当前任务自动创建可复用团队。</p>
        <input id="team-picker-search" class="team-picker-search" type="search" placeholder="搜索团队或成员" />
        <div id="team-picker-list" class="team-picker-list"></div>
        <footer><button id="clear-team-selection" class="ghost-button" type="button">使用自动团队</button></footer>
      </section>`;
    document.body.appendChild(modal);
    modal.addEventListener("click", (event) => {
      if (event.target?.hasAttribute?.("data-close-team-picker")) hideTeamPicker();
    });
    $("close-team-picker")?.addEventListener("click", hideTeamPicker);
    $("clear-team-selection")?.addEventListener("click", () => {
      selectedTeamId = null;
      if ($("team")) $("team").value = "";
      updateTeamPickerVisibility();
      hideTeamPicker();
    });
    $("team-picker-search")?.addEventListener("input", renderTeamPickerList);
  }
}

function getSelectedTeam() {
  return teamsCache.find((team) => team.id === selectedTeamId) || null;
}

function updateTeamPickerVisibility() {
  const button = $("team-picker-button");
  if (!button || !$("agent")) return;
  const isTeamAgent = $("agent").value === "team";
  button.classList.toggle("hidden", !isTeamAgent);
  const team = getSelectedTeam();
  button.textContent = team ? `团队：${team.name || shortId(team.id)}` : "团队：自动";
  button.title = team ? `当前团队：${team.name || team.id}` : "未选择团队。Team Agent 可自动创建可复用团队。";
  if (!isTeamAgent) hideTeamPicker();
}

function teamSearchText(team) {
  const members = (team.members || [])
    .map((member) => [member.role_name, member.name, member.description, member.persona_preset_id].filter(Boolean).join(" "))
    .join(" ");
  return [team.name, team.description, team.team_instructions, members].filter(Boolean).join(" ").toLowerCase();
}

async function deleteTeam(teamId) {
  const team = teamsCache.find((item) => item.id === teamId);
  const label = team?.name || teamId;
  if (!confirm(`确认删除团队“${label}”？此操作不可恢复。`)) return;
  const response = await apiFetch(`/api/teams/${encodeURIComponent(teamId)}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    const message = await response.text().catch(() => "");
    throw new Error(message || `删除团队失败: HTTP ${response.status}`);
  }
  if (selectedTeamId === teamId) {
    selectedTeamId = null;
    if ($("team")) $("team").value = "";
  }
  await loadTeams();
  updateTeamPickerVisibility();
}

async function deleteTeamStrict(teamId) {
  const team = teamsCache.find((item) => item.id === teamId);
  const label = team?.name || teamId;
  if (!window.confirm(`确认删除团队“${label}”？此操作不可恢复。`)) return false;
  const response = await apiFetch(`/api/teams/${encodeURIComponent(teamId)}`, {
    method: "DELETE",
  });
  if (!response.ok) {
    const message = await response.text().catch(() => "");
    throw new Error(message || `删除团队失败: HTTP ${response.status}`);
  }
  if (selectedTeamId === teamId) {
    selectedTeamId = null;
    if ($("team")) $("team").value = "";
  }
  teamsCache = teamsCache.filter((item) => item.id !== teamId);
  await loadTeams();
  updateTeamPickerVisibility();
  appendEvent("team:deleted", { team_id: teamId, name: label }, "success");
  return true;
}

function renderTeamPickerList() {
  const list = $("team-picker-list");
  if (!list) return;
  const query = String($("team-picker-search")?.value || "").trim().toLowerCase();
  const teams = query ? teamsCache.filter((team) => teamSearchText(team).includes(query)) : teamsCache;
  list.innerHTML = "";
  if (!teams.length) {
    const empty = document.createElement("div");
    empty.className = "empty-state compact";
    empty.textContent = query ? "没有匹配的团队。" : "还没有团队。可以不选择团队直接发送，让 Team Agent 自动创建。";
    list.appendChild(empty);
    return;
  }
  for (const team of teams) {
    const activeMembers = (team.members || []).filter((member) => member.enabled !== false);
    const row = document.createElement("div");
    row.className = "team-picker-row";
    const card = document.createElement("button");
    card.type = "button";
    card.className = `team-picker-item ${team.id === selectedTeamId ? "selected" : ""}`;
    card.innerHTML = `
      <strong>${escapeHtml(team.name || team.id)}</strong>
      <span>${escapeHtml(team.description || "自定义团队")}</span>
      <small>${activeMembers.length} 个成员${team.is_pinned ? " - 已置顶" : ""}${team.is_favorite ? " - 已收藏" : ""}</small>`;
    card.addEventListener("click", () => {
      selectedTeamId = team.id;
      if ($("team")) $("team").value = selectedTeamId || "";
      updateTeamPickerVisibility();
      hideTeamPicker();
    });
    row.appendChild(card);
    const deleteButton = document.createElement("button");
    deleteButton.type = "button";
    deleteButton.className = "list-delete-button team-delete-button";
    deleteButton.textContent = "×";
    deleteButton.title = "删除团队";
    deleteButton.setAttribute("aria-label", `删除团队 ${team.name || team.id}`);
    deleteButton.addEventListener("click", async (event) => {
      event.stopPropagation();
      deleteButton.disabled = true;
      try {
        const deleted = await deleteTeamStrict(team.id);
        if (!deleted) return;
        renderTeamPickerList();
      } catch (error) {
        alert(error?.message || String(error));
        appendEvent("team:delete-error", error?.message || String(error), "error");
      } finally {
        deleteButton.disabled = false;
      }
    });
    row.appendChild(deleteButton);
    list.appendChild(row);
  }
}

async function showTeamPicker() {
  if ($("agent").value !== "team") return;
  await loadTeams();
  const modal = $("team-picker-modal");
  if (!modal) return;
  renderTeamPickerList();
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");
  $("team-picker-search")?.focus();
}

function hideTeamPicker() {
  const modal = $("team-picker-modal");
  if (!modal) return;
  modal.classList.add("hidden");
  modal.setAttribute("aria-hidden", "true");
}

async function loadSessions() {
  const query = selectedProjectId === "favorites"
    ? "?favorites_only=true"
    : selectedProjectId
      ? `?project_id=${encodeURIComponent(selectedProjectId)}`
      : "";
  const response = await apiFetch(`/api/sessions${query}`);
  sessionsCache = await response.json();
  renderSessions(sessionsCache);
}

async function loadRuntime(runId = currentRunId, { sessionId = null, loadVersion = null } = {}) {
  if (!runId) return;
  const response = await apiFetch(`/api/chat/runs/${runId}/runtime`);
  if (!response.ok) return;
  const snapshot = await response.json();
  if (sessionId && (currentSessionId !== sessionId || historyLoadVersion !== loadVersion)) return;
  runtimeSnapshot = snapshot;
  renderRuntimePanels(runtimeSnapshot);
}

async function openSession(sessionId) {
  showChatView();
  const loadVersion = ++historyLoadVersion;
  if (historyLoadAbort) historyLoadAbort.abort();
  if (currentStreamAbort) {
    currentStreamAbort.abort();
    currentStreamAbort = null;
  }
  historyLoadAbort = new AbortController();
  let response;
  try {
    response = await apiFetch(
      `/api/sessions/${sessionId}?message_limit=200&run_limit=50`,
      { signal: historyLoadAbort.signal },
    );
  } catch (error) {
    if (error.name === "AbortError" || loadVersion !== historyLoadVersion) return;
    appendEvent("client:history-load-error", error.message || "加载会话失败", "error");
    return;
  }
  if (!response.ok) throw new Error(`加载会话失败：HTTP ${response.status}`);
  const detail = await response.json();
  if (loadVersion !== historyLoadVersion) return;
  currentSessionId = detail.session.id;
  currentRunId = detail.runs.length ? detail.runs.at(-1).id : null;
  $("active-session").textContent = detail.session.title;
  $("agent").value = detail.session.agent_id;
  activePersonaPresetId = detail.session.metadata?.persona_preset_id || "";
  renderPersonaPresets();
  selectedTeamId = detail.session.metadata?.team_id || null;
  selectedProjectId = detail.session.metadata?.project_id || null;
  renderProjects(projectsCache);
  updateTeamPickerVisibility();
  $("active-agent-label").textContent = agentLabels[detail.session.agent_id] || detail.session.agent_id;
  $("message-stream").innerHTML = "";
  $("event-log").innerHTML = "";
  resetRunVisualState();
  // Composer attachments are draft-only. They must never cross a session boundary.
  clearPendingAttachments();
  clearApprovalDock();
  for (const message of detail.messages) {
    appendMessage(
      message.role === "user" ? "user" : "assistant",
      message.content,
      message.attachments || [],
    );
  }
  if (!detail.messages.length) renderEmptyMessage();
  renderEmptyEvents();
  const latestRun = detail.runs.at(-1);
  setStatus(latestRun ? latestRun.status : "idle");
  updateRuntimeViews();
  renderSessions(sessionsCache);
  if (latestRun) {
    void loadHistoricalRunSidePanels(latestRun.id, {
      sessionId: detail.session.id,
      loadVersion,
    });
  }
}

function replayRunEventInChat(eventType, data = {}) {
  if (eventType === "todo:updated") {
    if (Number(data.depth || 0) > 0) appendSubTodoEvent(data);
    else appendTodoPanel(data);
    return;
  }
  if (eventType === "task:status") {
    if (data.status === "recovering" || data.resumed_from_run_id || String(data.status || "").startsWith("mcp:")) {
      appendInlineActivity(
        "task:status",
        data.status === "recovering" || data.resumed_from_run_id
          ? { status: `恢复 ${shortId(data.resumed_from_run_id || data.run_id)} 的任务`, ...data }
          : data,
        data.status === "mcp:loaded" ? "completed" : "running",
      );
    }
    return;
  }
  if (eventType.startsWith("tool:")) {
    appendInlineActivity(
      eventType,
      data,
      eventType === "tool:error" ? "failed" : eventType === "tool:result" ? "completed" : "running",
    );
    if (eventType === "tool:result") {
      const toolContent = data.result ?? data.content;
      const parsedToolContent = parseToolContent(toolContent);
      appendArtifactCard(parsedToolContent);
      appendFileArtifactCard(parsedToolContent);
    }
    return;
  }
  if (eventType.startsWith("sandbox:")) {
    appendInlineActivity(eventType, data, eventType === "sandbox:error" ? "failed" : "completed");
    return;
  }
  if (eventType === "done" || eventType === "error" || eventType === "task:cancelled") {
    completeCurrentTodos(data.status || (eventType === "error" ? "failed" : eventType === "task:cancelled" ? "cancelled" : "completed"));
  }
}

async function loadRunEvents(runId, { replayToChat = false, sessionId = null, loadVersion = null } = {}) {
  const response = await apiFetch(`/api/chat/runs/${runId}/events?limit=${RUN_EVENT_REPLAY_LIMIT}`);
  if (!response.ok) return;
  const payload = await response.json();
  if (sessionId && (currentSessionId !== sessionId || historyLoadVersion !== loadVersion)) return;
  $("event-log").innerHTML = "";
  if (replayToChat) resetRunVisualState({ removeExisting: true });
  if (payload.truncated) {
    appendEvent(
      "events:truncated",
      `历史事件共 ${payload.total} 条，仅展示最近 ${payload.events.length} 条，避免页面卡顿。`,
      "info",
    );
  }
  for (const item of payload.events || []) {
    let data = item.data_json;
    try {
      data = JSON.parse(data);
    } catch {}
    appendEvent(item.event_type, data, item.event_type.startsWith("tool:") ? "tool" : "neutral");
    if (replayToChat) replayRunEventInChat(item.event_type, data);
  }
  if (!(payload.events || []).length) renderEmptyEvents();
  // Historical replay must not query status through mutable global session/run IDs.
  if (!sessionId) await refreshStatus(false);
}

async function loadHistoricalRunSidePanels(runId, { sessionId, loadVersion } = {}) {
  try {
    await Promise.all([
      loadRunEvents(runId, { replayToChat: true, sessionId, loadVersion }),
      loadRuntime(runId, { sessionId, loadVersion }),
      loadPendingApprovals(),
    ]);
  } catch (error) {
    if (error.name === "AbortError" || (sessionId && historyLoadVersion !== loadVersion)) return;
    appendEvent("client:history-load-error", error.message || "history load failed", "error");
  }
}

async function submitMessage(message) {
  showChatView();
  await waitForAttachmentUploads();
  const attachments = getReadyAttachments();
  resetRunVisualState();
  appendMessage("user", message, attachments);
  clearPendingAttachments();
  setStatus("pending");
  const response = await apiFetch("/api/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message,
      agent_id: $("agent").value,
      team_id: $("agent").value === "team" ? selectedTeamId || null : null,
      project_id: selectedProjectId === "favorites" ? null : selectedProjectId,
      session_id: currentSessionId,
      persona_preset_id: activePersonaPresetId || null,
      clear_persona: !activePersonaPresetId && Boolean(currentSessionId),
      user_timezone: browserTimeZone(),
      attachments,
    }),
  });
  const payload = await response.json();
  if (!response.ok) throw new Error(payload.detail || "任务提交失败。");
  currentSessionId = payload.session_id;
  currentRunId = payload.run_id;
  $("active-session").textContent = `会话 ${shortId(currentSessionId)}`;
  updateRuntimeViews();
  await subscribeRun(currentSessionId, currentRunId);
}

async function refreshStatus(addEvent = true) {
  if (!currentSessionId) return;
  const query = currentRunId ? `?run_id=${encodeURIComponent(currentRunId)}` : "";
  const response = await apiFetch(`/api/chat/sessions/${currentSessionId}/status${query}`);
  const payload = await response.json();
  setStatus(payload.status);
  updateRunMetrics(payload);
  if (addEvent) appendEvent("status", payload, "info");
  await loadRuntime(payload.run_id || currentRunId);
}

async function cancelCurrentRun() {
  if (!currentSessionId) return;
  const response = await apiFetch(`/api/chat/sessions/${currentSessionId}/cancel`, { method: "POST" });
  const payload = await response.json();
  appendEvent("cancel", payload, payload.success ? "info" : "error");
  await refreshStatus();
}

async function resumeCurrentSession() {
  if (!currentSessionId) return;
  const response = await apiFetch(`/api/chat/sessions/${currentSessionId}/resume`, { method: "POST" });
  const payload = await response.json();
  if (!response.ok) {
    appendEvent("resume", payload.detail || payload, "error");
    return;
  }
  currentRunId = payload.run_id;
  setStatus(payload.status);
  updateRuntimeViews();
  appendEvent("resume", payload, "info");
  await subscribeRun(currentSessionId, currentRunId);
}

async function handleAuthSubmit(path, form) {
  setAuthError("");
  const payload = Object.fromEntries(new FormData(form).entries());
  const response = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
  const data = await response.json();
  if (!response.ok) {
    setAuthError(data.detail || "请求失败。");
    return;
  }
  token = data.access_token;
  user = data.user;
  localStorage.setItem(TOKEN_KEY, token);
  localStorage.setItem(USER_KEY, JSON.stringify(user));
  await bootApp();
}

async function loadSettingsPage() {
  const loaders = [loadLlmSettings(), loadMcpServers(), loadSkills(), loadMemories(), loadPersonas()];
  if (isAdminUser()) loaders.push(loadAdminMcpServers());
  else $("admin-mcp-card")?.classList.add("hidden");
  await Promise.all(loaders);
}

function renderPersonaPresets() {
  const list = $("persona-list");
  const picker = $("persona");
  if (!list || !picker) return;
  const query = ($("persona-search")?.value || "").trim().toLowerCase();
  const visible = personaPresets.filter((item) =>
    !query ||
    [item.name, item.description, ...(item.tags || [])].join(" ").toLowerCase().includes(query)
  );
  picker.innerHTML = `<option value="">不使用 Persona</option>${
    personaPresets.map((item) => `<option value="${escapeHtml(item.id)}">${escapeHtml(item.name)}</option>`).join("")
  }`;
  picker.value = activePersonaPresetId;
  list.innerHTML = visible.map((item) => `
    <article class="resource-item">
      <div><strong>${escapeHtml(item.avatar || "◉")} ${escapeHtml(item.name)}</strong>
      <p>${escapeHtml(item.description || "暂无简介")}</p>
      <small>${escapeHtml((item.tags || []).join(" · "))}</small></div>
      <div class="settings-actions">
        <button class="mini-button" data-persona-use="${escapeHtml(item.id)}">使用</button>
        <button class="mini-button" data-persona-edit="${escapeHtml(item.id)}">编辑</button>
        <button class="mini-button danger-button" data-persona-delete="${escapeHtml(item.id)}">删除</button>
      </div>
    </article>`).join("") || '<div class="empty-state compact">暂无 Persona</div>';
}

async function loadPersonas() {
  const response = await apiFetch("/api/persona-presets/?limit=200");
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    const note = $("persona-form-note");
    if (note) note.textContent = data.detail || `角色加载失败（HTTP ${response.status}）`;
    return;
  }
  const data = await response.json();
  personaPresets = data.presets || [];
  renderPersonaPresets();
}

function resetPersonaForm() {
  const form = $("persona-form");
  if (!form) return;
  form.reset();
  form.elements.id.value = "";
  $("persona-form-note").textContent = "";
}

function editPersonaPreset(item) {
  if (!item) return;
  const form = $("persona-form");
  form.classList.remove("hidden");
  form.elements.id.value = item.id;
  form.elements.name.value = item.name || "";
  form.elements.avatar.value = item.avatar || "";
  form.elements.description.value = item.description || "";
  form.elements.tags.value = (item.tags || []).join(", ");
  form.elements.system_prompt.value = item.system_prompt || "";
  form.elements.starter_prompts.value = (item.starter_prompts || [])
    .map((prompt) => typeof prompt.text === "string" ? prompt.text : Object.values(prompt.text || {}).join(" / "))
    .join("\n");
  form.elements.skill_names.value = (item.skill_names || []).join(", ");
}

async function savePersonaForm(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = form.elements.id.value;
  const payload = {
    name: form.elements.name.value.trim(),
    avatar: form.elements.avatar.value.trim() || null,
    description: form.elements.description.value.trim(),
    tags: form.elements.tags.value.split(",").map((value) => value.trim()).filter(Boolean),
    system_prompt: form.elements.system_prompt.value.trim(),
    starter_prompts: form.elements.starter_prompts.value
      .split("\n")
      .map((value) => value.trim())
      .filter(Boolean)
      .map((text) => ({ text })),
    skill_names: form.elements.skill_names.value.split(",").map((value) => value.trim()).filter(Boolean),
  };
  try {
    const response = await apiFetch(
      id ? `/api/persona-presets/${encodeURIComponent(id)}` : "/api/persona-presets/",
      { method: id ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) },
    );
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      $("persona-form-note").textContent =
        data.detail || `保存失败（HTTP ${response.status}）`;
      return;
    }
    $("persona-form-note").textContent = "已保存。";
    resetPersonaForm();
    $("persona-form").classList.add("hidden");
    await loadPersonas();
  } catch (error) {
    $("persona-form-note").textContent = error.message || "保存失败。";
  }
}

function isAdminUser() {
  return Array.isArray(user?.roles) && user.roles.includes("admin");
}

async function loadMemories() {
  const query = $("memory-search")?.value?.trim() || "";
  const memoryType = $("memory-type-filter")?.value || "";
  const response = await apiFetch(
    `/api/settings/memory?query=${encodeURIComponent(query)}&memory_type=${encodeURIComponent(memoryType)}`,
  );
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || "Memory 加载失败");
  renderMemorySettings(data);
}

function memoryTypeLabel(value) {
  return { user: "用户", feedback: "反馈", project: "项目", reference: "参考" }[value] || value || "未知";
}

function renderMemorySettings(data) {
  const status = $("settings-memory-status");
  const list = $("memory-list");
  const summary = $("memory-settings-summary");
  if (!status || !list || !summary) return;
  if (!data.enabled) {
    status.textContent = "已关闭";
    status.className = "state-badge muted";
    list.innerHTML = '<div class="empty-state compact">Memory 未启用，请设置 ENABLE_MEMORY=true 后重启服务。</div>';
    summary.innerHTML = "";
    return;
  }
  status.textContent = `${data.count || 0} 条`;
  status.className = `state-badge ${data.count ? "ok" : "muted"}`;
  summary.innerHTML = [
    `<span>总数 <b>${data.count || 0}</b></span>`,
    `<span>用户 <b>${data.by_type?.user || 0}</b></span>`,
    `<span>项目 <b>${data.by_type?.project || 0}</b></span>`,
    `<span>自动 <b>${data.by_source?.auto_retained || 0}</b></span>`,
    `<span>向量 <b>${data.embedding ? "已启用" : "文本检索"}</b></span>`,
  ].join("");
  list.innerHTML = "";
  if (!data.memories?.length) {
    list.innerHTML = '<div class="empty-state compact">还没有符合条件的记忆。</div>';
    return;
  }
  for (const memory of data.memories) {
    const card = document.createElement("article");
    card.className = "memory-item";
    card.innerHTML = `
      <div class="memory-item-head">
        <div><strong>${escapeHtml(memory.title || memory.summary || "未命名记忆")}</strong>
        <span>${escapeHtml(memoryTypeLabel(memory.type))} · ${escapeHtml(memory.source || "manual")}</span></div>
        <button class="mini-button danger-button" type="button">删除</button>
      </div>
      <p>${escapeHtml(memory.summary || memory.preview || "")}</p>
      <details><summary>查看完整内容</summary><pre>${escapeHtml(memory.text || "")}</pre></details>
      <small>${escapeHtml((memory.tags || []).join(" · "))}</small>
    `;
    card.querySelector("button").addEventListener("click", async () => {
      if (!confirm(`删除记忆“${memory.title || memory.memory_id}”？`)) return;
      const response = await apiFetch(`/api/settings/memory/${encodeURIComponent(memory.memory_id)}`, { method: "DELETE" });
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        alert(error.detail || "删除记忆失败");
        return;
      }
      renderMemorySettings(await response.json());
    });
    list.appendChild(card);
  }
}

async function saveMemory(event) {
  event.preventDefault();
  const form = $("memory-form");
  const response = await apiFetch("/api/settings/memory", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      content: form.content.value.trim(),
      title: form.title.value.trim() || null,
      context: form.context.value,
      tags: form.tags.value.split(",").map((item) => item.trim()).filter(Boolean),
    }),
  });
  const data = await response.json();
  $("memory-settings-note").textContent = response.ok
    ? "记忆已保存到 MongoDB。"
    : data.detail || "记忆保存失败。";
  if (response.ok) {
    form.reset();
    await loadMemories();
  }
}

async function loadLlmSettings() {
  const response = await apiFetch("/api/settings/llm-profiles");
  const data = await response.json();
  renderLlmProfiles(data.profiles || []);
}

async function saveLlmSettings(event) {
  event.preventDefault();
  const form = $("llm-settings-form");
  const response = await apiFetch("/api/settings/llm-profiles", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: form.name.value.trim(),
      api_base: form.api_base.value.trim(),
      api_key: form.api_key.value.trim(),
      model: form.model.value.trim(),
      supports_vision: form.supports_vision.checked,
      image_url_to_base64: form.image_url_to_base64.checked,
      enabled: form.enabled.checked,
    }),
  });
  $("llm-settings-note").textContent = response.ok ? "模型配置已保存。" : "模型配置保存失败。";
  form.reset();
  form.supports_vision.checked = false;
  form.image_url_to_base64.checked = false;
  form.enabled.checked = true;
  if (response.ok) {
    form.classList.add("hidden");
    $("show-llm-form").textContent = "添加模型";
  }
  await loadLlmSettings();
}

function renderLlmProfiles(profiles) {
  const list = $("llm-profile-list");
  list.innerHTML = "";
  if (!profiles.length) {
    list.innerHTML = '<div class="empty-state compact">还没有模型配置，将回退使用 .env 中的模型。</div>';
    return;
  }
  for (const profile of profiles) {
    const row = document.createElement("div");
    row.className = `resource-item ${profile.active ? "active" : ""}`;
    const profileMeta = [
      profile.model || "",
      profile.api_base || "",
      `Key: ${profile.api_key_set ? "saved" : "not set"}`,
      profile.supports_vision ? "vision" : "",
      profile.image_url_to_base64 ? "base64 images" : "",
      profile.active ? "default" : "",
    ].filter(Boolean).join(" - ");
    row.innerHTML = `<div><strong>${escapeHtml(profile.name || profile.model)}</strong><span>${escapeHtml(profileMeta)}</span></div>`;
    const actions = document.createElement("div");
    actions.className = "resource-actions";

    const toggle = document.createElement("label");
    toggle.className = "toggle-label";
    toggle.innerHTML = `<input type="checkbox" ${profile.enabled ? "checked" : ""}/> 启用`;
    toggle.querySelector("input").addEventListener("change", async (event) => {
      await apiFetch(`/api/settings/llm-profiles/${profile.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: event.target.checked }),
      });
      await loadLlmSettings();
    });

    const activate = document.createElement("button");
    activate.className = "mini-button";
    activate.type = "button";
    activate.textContent = profile.active ? "默认" : "设为默认";
    activate.disabled = Boolean(profile.active);
    activate.addEventListener("click", async () => {
      await apiFetch(`/api/settings/llm-profiles/${profile.id}/activate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ active: true }),
      });
      await loadLlmSettings();
    });

    const remove = document.createElement("button");
    remove.className = "mini-button";
    remove.type = "button";
    remove.textContent = "删除";
    remove.addEventListener("click", async () => {
      await apiFetch(`/api/settings/llm-profiles/${profile.id}`, { method: "DELETE" });
      await loadLlmSettings();
    });
    actions.append(toggle, activate, remove);
    row.append(actions);
    list.appendChild(row);
  }
}

function renderMcpServers(servers) {
  const list = $("mcp-list");
  list.innerHTML = "";
  if (!servers.length) {
    list.innerHTML = '<div class="empty-state compact">还没有配置 MCP 服务。</div>';
    return;
  }
  for (const server of servers) {
    const row = document.createElement("div");
    row.className = "resource-item";
    row.innerHTML = `<div><strong>${escapeHtml(server.name)}</strong><span>${escapeHtml(server.url || server.command || "no command")} ${escapeHtml((server.args || []).join(" "))}</span></div>`;
    const actions = document.createElement("div");
    actions.className = "resource-actions";
    const edit = document.createElement("button");
    edit.className = "mini-button";
    edit.type = "button";
    edit.textContent = "编辑";
    edit.addEventListener("click", () => editMcpServer(server));
    const toggle = document.createElement("label");
    toggle.className = "toggle-label";
    toggle.innerHTML = `<input type="checkbox" ${server.enabled ? "checked" : ""}/> 启用`;
    toggle.querySelector("input").addEventListener("change", async (event) => {
      const serverId = encodeURIComponent(server.id || server.name);
      await apiFetch(`/api/settings/mcp/${serverId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: event.target.checked }),
      });
      await loadMcpServers();
    });
    const remove = document.createElement("button");
    remove.className = "mini-button";
    remove.type = "button";
    remove.textContent = "删除";
    remove.addEventListener("click", async () => {
      const serverId = encodeURIComponent(server.id || server.name);
      await apiFetch(`/api/settings/mcp/${serverId}`, { method: "DELETE" });
      await loadMcpServers();
    });
    actions.append(edit, toggle, remove);
    row.append(actions);
    list.appendChild(row);
  }
}

function mcpServerToConfig(server) {
  const transport =
    server.url && !server.command && ["sandbox", "stdio"].includes(String(server.transport || "").toLowerCase())
      ? "streamable_http"
      : server.transport || normalizeMcpTransport("", Boolean(server.url));
  const config = {
    transport,
    enabled: server.enabled !== false,
  };
  if (server.url) config.url = server.url;
  if (server.headers && Object.keys(server.headers).length) config.headers = server.headers;
  if (server.command) config.command = server.command;
  if (server.args && server.args.length) config.args = server.args;
  if (server.env_keys && server.env_keys.length) config.env_keys = server.env_keys;
  return { mcpServers: { [server.name]: config } };
}

function resetMcpFormMode() {
  const form = $("mcp-form");
  form.dataset.editServerId = "";
  const button = form.querySelector('button[type="submit"]');
  if (button) button.textContent = "导入 MCP 配置";
}

function editMcpServer(server) {
  const form = $("mcp-form");
  form.classList.remove("hidden");
  form.dataset.editServerId = server.id || server.name;
  form.mcp_json.value = JSON.stringify(mcpServerToConfig(server), null, 2);
  form.enabled.checked = server.enabled !== false;
  const button = form.querySelector('button[type="submit"]');
  if (button) button.textContent = "保存 MCP 修改";
  const trigger = $("show-mcp-form");
  if (trigger) trigger.textContent = "收起";
  form.scrollIntoView({ behavior: "smooth", block: "start" });
}

async function loadMcpServers() {
  const response = await apiFetch("/api/settings/mcp");
  const data = await response.json();
  renderMcpServers(data.servers || []);
}

function renderAdminMcpRoleOptions(selectedRoles = []) {
  const target = $("admin-mcp-role-options");
  if (!target) return;
  target.innerHTML = "";
  for (const role of adminMcpRoles) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "checkbox";
    input.name = "allowed_roles";
    input.value = role.name;
    input.checked = selectedRoles.includes(role.name);
    label.append(input, document.createTextNode(role.name));
    target.appendChild(label);
  }
  if (!adminMcpRoles.length) target.textContent = "未加载角色。";
}

function resetAdminMcpForm() {
  const form = $("admin-mcp-form");
  if (!form) return;
  form.reset();
  form.dataset.editName = "";
  form.name.disabled = false;
  form.enabled.checked = true;
  form.transport.value = "streamable_http";
  renderAdminMcpRoleOptions([]);
  const submit = form.querySelector('button[type="submit"]');
  if (submit) submit.textContent = "保存系统 MCP";
}

function editAdminMcpServer(server) {
  const form = $("admin-mcp-form");
  if (!form) return;
  form.classList.remove("hidden");
  form.dataset.editName = server.name;
  form.name.value = server.name;
  form.name.disabled = true;
  form.transport.value = server.transport || "streamable_http";
  form.url.value = server.url || "";
  form.command.value = server.command || "";
  form.headers.value = server.headers && Object.keys(server.headers).length ? JSON.stringify(server.headers, null, 2) : "";
  form.enabled.checked = server.enabled !== false;
  renderAdminMcpRoleOptions(server.allowed_roles || []);
  const submit = form.querySelector('button[type="submit"]');
  if (submit) submit.textContent = "保存修改";
  $("show-admin-mcp-form").textContent = "收起";
  form.scrollIntoView({ behavior: "smooth", block: "start" });
}

function renderAdminMcpTools(container, server, tools) {
  container.innerHTML = "";
  for (const tool of tools) {
    const row = document.createElement("article");
    row.className = "admin-tool-row";
    const main = document.createElement("div");
    main.innerHTML = `<strong>${escapeHtml(tool.name)}</strong><p>${escapeHtml(tool.description || "没有工具说明")}</p>`;
    const controls = document.createElement("div");
    controls.className = "resource-actions";
    const enabled = document.createElement("label");
    enabled.className = "toggle-label";
    enabled.innerHTML = `<input type="checkbox" ${tool.system_disabled ? "" : "checked"}/> 启用`;
    const roleSelect = document.createElement("select");
    roleSelect.multiple = true;
    roleSelect.title = "允许使用该工具的角色";
    for (const role of adminMcpRoles) {
      const option = document.createElement("option");
      option.value = role.name;
      option.textContent = role.name;
      option.selected = (tool.allowed_roles || []).includes(role.name);
      roleSelect.appendChild(option);
    }
    const save = async () => {
      const allowed_roles = Array.from(roleSelect.selectedOptions).map((option) => option.value);
      const response = await apiFetch(`/api/admin/mcp/${encodeURIComponent(server.name)}/tools/${encodeURIComponent(tool.name)}/policy`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ disabled: !enabled.querySelector("input").checked, allowed_roles }),
      });
      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        alert(data.detail || "保存工具策略失败。");
      }
    };
    enabled.querySelector("input").addEventListener("change", save);
    roleSelect.addEventListener("change", save);
    controls.append(enabled, roleSelect);
    row.append(main, controls);
    container.appendChild(row);
  }
}

function renderAdminMcpServers(servers) {
  const list = $("admin-mcp-list");
  if (!list) return;
  list.innerHTML = "";
  if (!servers.length) {
    list.innerHTML = '<div class="empty-state compact">还没有配置系统 MCP。</div>';
    return;
  }
  for (const server of servers) {
    const row = document.createElement("div");
    row.className = "resource-item";
    const info = document.createElement("div");
    const roleText = (server.allowed_roles || []).length ? `角色：${server.allowed_roles.join(", ")}` : "角色：全部";
    info.innerHTML = `<strong>${escapeHtml(server.name)}</strong><span>${escapeHtml(server.transport || "")} · ${escapeHtml(roleText)}</span>`;
    const actions = document.createElement("div");
    actions.className = "resource-actions";
    const edit = document.createElement("button");
    edit.className = "mini-button";
    edit.type = "button";
    edit.textContent = "编辑";
    edit.addEventListener("click", () => editAdminMcpServer(server));
    const toggle = document.createElement("label");
    toggle.className = "toggle-label";
    toggle.innerHTML = `<input type="checkbox" ${server.enabled ? "checked" : ""}/> 启用`;
    toggle.querySelector("input").addEventListener("change", async (event) => {
      await apiFetch(`/api/admin/mcp/${encodeURIComponent(server.name)}/toggle`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: event.target.checked }),
      });
      await loadAdminMcpServers();
    });
    const tools = document.createElement("button");
    tools.className = "mini-button";
    tools.type = "button";
    tools.textContent = "工具";
    const toolList = document.createElement("div");
    toolList.className = "admin-tool-list hidden";
    tools.addEventListener("click", async () => {
      if (!toolList.classList.contains("hidden")) {
        toolList.classList.add("hidden");
        return;
      }
      tools.disabled = true;
      tools.textContent = "发现中";
      const response = await apiFetch(`/api/admin/mcp/${encodeURIComponent(server.name)}/tools`);
      const data = await response.json().catch(() => ({}));
      tools.disabled = false;
      tools.textContent = "工具";
      if (!response.ok || data.error) toolList.textContent = data.error || data.detail || "工具发现失败。";
      else renderAdminMcpTools(toolList, server, data.tools || []);
      toolList.classList.remove("hidden");
    });
    const remove = document.createElement("button");
    remove.className = "mini-button";
    remove.type = "button";
    remove.textContent = "删除";
    remove.addEventListener("click", async () => {
      if (!confirm(`删除系统 MCP “${server.name}”？所有用户将立即失去访问权限。`)) return;
      await apiFetch(`/api/admin/mcp/${encodeURIComponent(server.name)}`, { method: "DELETE" });
      await loadAdminMcpServers();
    });
    actions.append(edit, toggle, tools, remove);
    row.append(info, actions, toolList);
    list.appendChild(row);
  }
}

async function loadAdminMcpServers() {
  const card = $("admin-mcp-card");
  if (!card || !isAdminUser()) return;
  const [rolesResponse, serversResponse] = await Promise.all([apiFetch("/api/admin/mcp/roles"), apiFetch("/api/admin/mcp/")]);
  if (!rolesResponse.ok || !serversResponse.ok) {
    card.classList.add("hidden");
    return;
  }
  adminMcpRoles = (await rolesResponse.json()).roles || [];
  adminMcpServers = (await serversResponse.json()).servers || [];
  card.classList.remove("hidden");
  renderAdminMcpRoleOptions([]);
  renderAdminMcpServers(adminMcpServers);
}

async function saveAdminMcpServer(event) {
  event.preventDefault();
  const form = $("admin-mcp-form");
  let headers = null;
  const rawHeaders = form.headers.value.trim();
  if (rawHeaders) {
    try { headers = JSON.parse(rawHeaders); }
    catch { alert("请求头必须是合法 JSON。"); return; }
  }
  const name = form.dataset.editName || form.name.value.trim();
  const payload = {
    name: form.name.value.trim(), transport: form.transport.value, enabled: form.enabled.checked,
    url: form.url.value.trim() || null, command: form.command.value.trim() || null, headers, env_keys: [],
    allowed_roles: Array.from(form.querySelectorAll('input[name="allowed_roles"]:checked')).map((input) => input.value),
  };
  const response = await apiFetch(`/api/admin/mcp/${encodeURIComponent(name)}`, {
    method: form.dataset.editName ? "PUT" : "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    alert(data.detail || "保存系统 MCP 失败。");
    return;
  }
  resetAdminMcpForm();
  form.classList.add("hidden");
  $("show-admin-mcp-form").textContent = "添加系统 MCP";
  await loadAdminMcpServers();
}

async function addMcpServer(event) {
  event.preventDefault();
  const form = $("mcp-form");
  const editServerId = form.dataset.editServerId || "";
  let config = {};
  try {
    config = JSON.parse(form.mcp_json.value || "{}");
  } catch {
    alert("MCP JSON 不合法。");
    return;
  }
  const servers = config.mcpServers || config.mcp_servers || config.servers || {};
  const entries = Array.isArray(servers)
    ? servers.map((server) => [server.name, server])
    : Object.entries(servers);
  if (!entries.length) {
    alert("没有找到 MCP 服务，请使用 mcpServers 配置格式。");
    return;
  }
  for (const [name, server] of entries) {
    const transport = normalizeMcpTransport(server.transport || server.type, Boolean(server.url));
    const path = editServerId
      ? `/api/settings/mcp/${encodeURIComponent(editServerId)}`
      : "/api/settings/mcp";
    await apiFetch(path, {
      method: editServerId ? "PUT" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: String(name || server.name || "").trim(),
        command: server.command || "",
        args: Array.isArray(server.args) ? server.args : [],
        env: server.env || {},
        env_keys: Array.isArray(server.env_keys) ? server.env_keys : [],
        url: server.url || "",
        headers: server.headers || {},
        transport,
        enabled: form.enabled.checked && server.enabled !== false,
      }),
    });
    if (editServerId) break;
  }
  form.reset();
  resetMcpFormMode();
  form.enabled.checked = true;
  form.classList.add("hidden");
  await loadMcpServers();
}

function normalizeMcpTransport(value, hasUrl = false) {
  const normalized = String(value || "").replaceAll("-", "_").toLowerCase();
  const aliases = {
    streamablehttp: "streamable_http",
    streamable_http: "streamable_http",
    http: "streamable_http",
    url: "streamable_http",
    sse: "sse",
    sandbox: "sandbox",
    stdio: "sandbox",
  };
  return aliases[normalized] || (hasUrl ? "streamable_http" : "sandbox");
}

function renderSkills(skills, warnings = []) {
  skillsCache = skills || [];
  const list = $("skill-list");
  const count = $("skill-count");
  if (count) count.textContent = String(skillsCache.length);
  list.innerHTML = "";
  for (const warning of warnings || []) {
    const warningRow = document.createElement("div");
    warningRow.className = "skill-warning";
    warningRow.textContent = `部分 Skill 同步到 /skills/ 失败：${warning}`;
    list.appendChild(warningRow);
  }
  if (!skillsCache.length) {
    list.insertAdjacentHTML("beforeend", '<div class="empty-state compact">还没有导入 Skill。</div>');
    renderSkillEditor(null);
    return;
  }
  for (const skill of skillsCache) {
    const row = document.createElement("div");
    row.className = `resource-item skill-row ${skill.id === selectedSkillId ? "active" : ""}`;
    const meta = [
      `${skill.file_count || skill.file_paths?.length || 1} 个文件`,
      skill.enabled === false ? "已停用" : "已启用",
      skill.installed_from || "",
    ].filter(Boolean).join(" · ");
    row.title = skill.description || meta || skill.name;
    row.innerHTML = `<div><strong>${escapeHtml(skill.name)}</strong><small>${escapeHtml(meta)}</small></div>`;
    row.addEventListener("click", () => {
      if (selectedSkillId === skill.id) closeSkillEditor();
      else editSkill(skill.id);
    });

    const actions = document.createElement("div");
    actions.className = "resource-actions";
    const toggle = document.createElement("label");
    toggle.className = "toggle-label";
    toggle.innerHTML = `<input type="checkbox" ${skill.enabled !== false ? "checked" : ""}/> 启用`;
    toggle.addEventListener("click", (event) => event.stopPropagation());
    toggle.querySelector("input").addEventListener("change", async (event) => {
      await apiFetch(`/api/settings/skills/${encodeURIComponent(skill.id)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: event.target.checked }),
      });
      await loadSkills();
    });
    const remove = document.createElement("button");
    remove.className = "mini-button";
    remove.type = "button";
    remove.textContent = "删除";
    remove.addEventListener("click", async (event) => {
      event.stopPropagation();
      if (!confirm(`删除 Skill：${skill.name}？`)) return;
      await apiFetch(`/api/settings/skills/${encodeURIComponent(skill.id)}`, { method: "DELETE" });
      if (selectedSkillId === skill.id) {
        selectedSkillId = null;
        selectedSkillFiles = {};
        selectedSkillPath = "";
        collapsedSkillFolders.clear();
      }
      await loadSkills();
    });
    actions.append(toggle, remove);
    row.append(actions);
    list.appendChild(row);
  }
}

async function loadSkills() {
  const response = await apiFetch("/api/settings/skills");
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "加载 Skill 列表失败。");
    renderSkills([]);
    return;
  }
  renderSkills(data.skills || [], data.warnings || []);
  await loadSkillMarketplace();
}

function selectedSkillZipFile() {
  const form = $("skill-form");
  const file = form?.file?.files?.[0];
  if (!file || !String(file.name || "").toLowerCase().endsWith(".zip")) return null;
  return file;
}

function selectedPreviewSkillNames() {
  return Array.from(document.querySelectorAll("#skill-preview input[data-skill-name]:checked")).map((node) => node.dataset.skillName);
}

function renderSkillPreview(payload) {
  latestSkillPreview = payload || null;
  const preview = $("skill-preview");
  if (!preview) return;
  const skills = payload?.skills || [];
  if (!skills.length) {
    preview.innerHTML = '<div class="empty-state compact">没有发现可导入的 Skill。</div>';
    return;
  }
  preview.innerHTML = "";
  const head = document.createElement("div");
  head.className = "preview-head";
  head.textContent = `发现 ${skills.length} 个 Skill，请只勾选本次要导入的 Skill。`;
  preview.appendChild(head);
  for (const skill of skills) {
    const fileCount = Number(skill.file_count || skill.files?.length || 0);
    const tooManyFiles = fileCount > 100;
    const row = document.createElement("label");
    row.className = "skill-preview-row";
    if (tooManyFiles) row.classList.add("disabled");
    row.innerHTML = `<input type="checkbox" data-skill-name="${escapeHtml(skill.name)}" ${skills.length === 1 && !tooManyFiles ? "checked" : ""} ${tooManyFiles ? "disabled" : ""}>
      <span><strong>${escapeHtml(skill.name)}</strong><em>${escapeHtml(skill.description || "")}</em><small>${escapeHtml(tooManyFiles ? `文件数 ${fileCount}，超过 100，不能直接导入` : ((skill.files || []).join(", ") || `${fileCount} 个文件`))}</small></span>`;
    preview.appendChild(row);
  }
}

async function previewSkillZip() {
  const file = selectedSkillZipFile();
  if (!file) {
    alert("请先选择 .zip Skill 文件。");
    return;
  }
  const body = new FormData();
  body.set("file", file);
  const response = await apiFetch("/api/settings/skills/preview-zip", { method: "POST", body });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "预览 ZIP 失败。");
    return;
  }
  renderSkillPreview(data);
}

async function importSkillZip(file, enabled, selectedNames = []) {
  const body = new FormData();
  body.set("file", file);
  body.set("enabled", enabled ? "true" : "false");
  if (selectedNames.length) body.set("skill_names", JSON.stringify(selectedNames));
  const response = await apiFetch("/api/settings/skills/import-zip", { method: "POST", body });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "导入 ZIP Skill 失败。");
  renderSkillPreview({ skills: (data.imported || []).map((name) => ({ name, file_count: 0 })) });
  return data;
}

async function previewGithubSkill() {
  const form = $("skill-form");
  const repoUrl = form.github_url.value.trim();
  const branch = form.github_branch.value.trim() || "main";
  if (!repoUrl) {
    alert("请填写 GitHub 仓库地址。");
    return;
  }
  const response = await apiFetch("/api/settings/skills/preview-github", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ repo_url: repoUrl, branch }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "预览 GitHub Skills 失败。");
    return;
  }
  renderSkillPreview(data);
}

async function installGithubSkill() {
  const form = $("skill-form");
  const repoUrl = form.github_url.value.trim();
  const branch = form.github_branch.value.trim() || "main";
  const selectedNames = selectedPreviewSkillNames();
  if (!repoUrl) {
    alert("请填写 GitHub 仓库地址。");
    return;
  }
  const response = await apiFetch("/api/settings/skills/install-github", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ repo_url: repoUrl, branch, enabled: form.enabled.checked, skill_names: selectedNames }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(data.errors)
      ? data.errors.join("\n")
      : (data.detail || "安装 GitHub Skills 失败。");
    alert(detail);
    return;
  }
  if (Array.isArray(data.errors) && data.errors.length) {
    alert(`部分 Skill 未安装：\n${data.errors.join("\n")}`);
  }
  renderSkillPreview({ skills: (data.imported || []).map((name) => ({ name, file_count: 0 })) });
  await loadSkills();
}

async function importSkill(event) {
  event.preventDefault();
  const form = $("skill-form");
  const file = form.file.files[0];
  if (file && String(file.name || "").toLowerCase().endsWith(".zip")) {
    try {
      await importSkillZip(file, form.enabled.checked, selectedPreviewSkillNames());
    } catch (error) {
      alert(error.message || "导入 ZIP Skill 失败。");
      return;
    }
    form.reset();
    resetSkillFormMode();
    form.enabled.checked = true;
    form.classList.add("hidden");
    await loadSkills();
    return;
  }
  const body = new FormData();
  body.set("name", form.name.value.trim());
  body.set("description", form.description.value.trim());
  body.set("enabled", form.enabled.checked ? "true" : "false");
  body.set("content", form.content.value || "");
  if (file) body.set("file", file);
  const response = await apiFetch("/api/settings/skills", { method: "POST", body });
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    alert(data.detail || "导入 Skill 失败。");
    return;
  }
  form.reset();
  resetSkillFormMode();
  form.enabled.checked = true;
  form.classList.add("hidden");
  await loadSkills();
}

function resetSkillFormMode() {
  const form = $("skill-form");
  form.dataset.editSkillId = "";
  const button = form.querySelector('button[type="submit"]');
  if (button) button.textContent = "导入 Skill";
  const preview = $("skill-preview");
  if (preview) preview.innerHTML = "";
  latestSkillPreview = null;
}

function encodeSkillFilePath(path) {
  return String(path || "").split("/").map(encodeURIComponent).join("/");
}

async function editSkill(skillId) {
  selectedSkillId = skillId;
  collapsedSkillFolders.clear();
  renderSkills(skillsCache);
  const response = await apiFetch(`/api/settings/skills/${encodeURIComponent(skillId)}/files`);
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !data.skill) {
    alert(data.detail || "无法读取 Skill。");
    return;
  }
  selectedSkillFiles = data.files || data.skill.files || {};
  selectedSkillPath = selectedSkillPath && selectedSkillFiles[selectedSkillPath] !== undefined
    ? selectedSkillPath
    : (selectedSkillFiles["SKILL.md"] !== undefined ? "SKILL.md" : Object.keys(selectedSkillFiles).sort()[0] || "");
  renderSkillEditor(data.skill);
}

function closeSkillEditor() {
  selectedSkillId = null;
  selectedSkillFiles = {};
  selectedSkillPath = "";
  collapsedSkillFolders.clear();
  renderSkills(skillsCache);
  renderSkillEditor(null);
}

function renderSkillEditor(skill) {
  const panel = $("skill-editor");
  if (!panel) return;
  if (!skill) {
    panel.innerHTML = '<div class="empty-state compact">选择一个 Skill 后，可以像文件树一样编辑 `SKILL.md` 和辅助脚本/模板文件。</div>';
    return;
  }
  const filePaths = Object.keys(selectedSkillFiles).sort();
  const activeContent = selectedSkillFiles[selectedSkillPath] ?? "";
  panel.innerHTML = `
    <div class="skill-editor-head">
      <div>
        <p class="eyebrow">文件树编辑</p>
        <h3>${escapeHtml(skill.name)}</h3>
      </div>
      <div class="settings-actions">
        <button id="skill-add-file" class="mini-button" type="button">新建文件</button>
        <button id="skill-save-all" class="primary-button" type="button">保存 Skill</button>
        <button id="skill-close-editor" class="mini-button" type="button">关闭详情</button>
      </div>
    </div>
    <div class="skill-meta-grid">
      <label>名称<input id="skill-editor-name" value="${escapeHtml(skill.name || "")}" /></label>
      <label>描述<input id="skill-editor-description" value="${escapeHtml(skill.description || "")}" /></label>
      <label class="check-row"><input id="skill-editor-enabled" type="checkbox" ${skill.enabled !== false ? "checked" : ""}/> 启用</label>
    </div>
    <div class="skill-file-workspace">
      <nav id="skill-file-tree" class="skill-file-tree"></nav>
      <div class="skill-file-editor">
        <div class="skill-file-toolbar">
          <strong>${escapeHtml(selectedSkillPath || "未选择文件")}</strong>
          <div class="settings-actions">
            <button id="skill-save-file" class="mini-button" type="button">保存文件</button>
            <button id="skill-delete-file" class="mini-button danger-button" type="button">删除文件</button>
          </div>
        </div>
        <textarea id="skill-file-content" spellcheck="false">${escapeHtml(activeContent)}</textarea>
      </div>
    </div>
  `;
  renderSkillFileTree(filePaths);
  $("skill-file-content")?.addEventListener("input", (event) => {
    if (selectedSkillPath) selectedSkillFiles[selectedSkillPath] = event.target.value;
  });
  $("skill-add-file")?.addEventListener("click", addSkillFile);
  $("skill-save-file")?.addEventListener("click", saveActiveSkillFile);
  $("skill-delete-file")?.addEventListener("click", deleteActiveSkillFile);
  $("skill-save-all")?.addEventListener("click", saveSkillMetadataAndFiles);
  $("skill-close-editor")?.addEventListener("click", closeSkillEditor);
}

function renderSkillFileTree(filePaths) {
  const tree = $("skill-file-tree");
  if (!tree) return;
  tree.innerHTML = "";
  if (!filePaths.length) {
    tree.innerHTML = '<div class="empty-state compact">暂无文件。</div>';
    return;
  }
  const folders = new Set();
  const folderAncestors = (path) => path.split("/").slice(0, -1).map((_, index, parts) => parts.slice(0, index + 1).join("/"));
  for (const path of filePaths) {
    const parts = path.split("/");
    parts.slice(0, -1).reduce((prefix, part) => {
      const next = prefix ? `${prefix}/${part}` : part;
      folders.add(next);
      return next;
    }, "");
  }
  for (const folder of Array.from(folders).sort()) {
    if (folderAncestors(folder).some((ancestor) => collapsedSkillFolders.has(ancestor))) continue;
    const node = document.createElement("button");
    node.type = "button";
    node.className = "skill-tree-folder";
    node.style.paddingLeft = `${folder.split("/").length * 10}px`;
    const isCollapsed = collapsedSkillFolders.has(folder);
    node.textContent = `${isCollapsed ? "▸" : "▾"} ${folder.split("/").at(-1)}/`;
    node.title = isCollapsed ? "展开文件夹" : "收起文件夹";
    node.addEventListener("click", () => {
      if (collapsedSkillFolders.has(folder)) collapsedSkillFolders.delete(folder);
      else collapsedSkillFolders.add(folder);
      renderSkillFileTree(Object.keys(selectedSkillFiles).sort());
    });
    tree.appendChild(node);
  }
  for (const path of filePaths) {
    const parentFolders = folderAncestors(path);
    if (parentFolders.some((folder) => collapsedSkillFolders.has(folder))) continue;
    const button = document.createElement("button");
    button.type = "button";
    button.className = `skill-tree-file ${path === selectedSkillPath ? "active" : ""}`;
    button.style.paddingLeft = `${Math.max(0, path.split("/").length - 1) * 12 + 10}px`;
    button.textContent = path.split("/").at(-1);
    button.title = path;
    button.addEventListener("click", () => {
      selectedSkillPath = path;
      renderSkillEditor(skillsCache.find((item) => item.id === selectedSkillId) || { name: "" });
    });
    tree.appendChild(button);
  }
}

async function addSkillFile() {
  const path = prompt("输入新文件路径，例如 scripts/build.py 或 references/style.md");
  if (!path) return;
  const normalized = path.replaceAll("\\", "/").replace(/^\/+/, "").trim();
  if (!normalized || normalized.includes("..")) {
    alert("文件路径不合法。");
    return;
  }
  selectedSkillFiles[normalized] = selectedSkillFiles[normalized] || "";
  selectedSkillPath = normalized;
  renderSkillEditor(skillsCache.find((item) => item.id === selectedSkillId) || { name: "" });
}

async function saveActiveSkillFile() {
  if (!selectedSkillId || !selectedSkillPath) return;
  const content = $("skill-file-content")?.value ?? selectedSkillFiles[selectedSkillPath] ?? "";
  selectedSkillFiles[selectedSkillPath] = content;
  const response = await apiFetch(`/api/settings/skills/${encodeURIComponent(selectedSkillId)}/files/${encodeSkillFilePath(selectedSkillPath)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ content }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "保存文件失败。");
    return;
  }
  selectedSkillFiles = data.skill?.files || selectedSkillFiles;
  await loadSkills();
  await editSkill(selectedSkillId);
}

async function deleteActiveSkillFile() {
  if (!selectedSkillId || !selectedSkillPath) return;
  if (selectedSkillPath.toLowerCase() === "skill.md") {
    alert("SKILL.md 是入口文件，不能删除。");
    return;
  }
  if (!confirm(`删除文件：${selectedSkillPath}？`)) return;
  const response = await apiFetch(`/api/settings/skills/${encodeURIComponent(selectedSkillId)}/files/${encodeSkillFilePath(selectedSkillPath)}`, { method: "DELETE" });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "删除文件失败。");
    return;
  }
  selectedSkillFiles = data.skill?.files || {};
  selectedSkillPath = selectedSkillFiles["SKILL.md"] !== undefined ? "SKILL.md" : Object.keys(selectedSkillFiles).sort()[0] || "";
  await loadSkills();
  await editSkill(selectedSkillId);
}

async function saveSkillMetadataAndFiles() {
  if (!selectedSkillId) return;
  const activeContent = $("skill-file-content")?.value;
  if (selectedSkillPath && activeContent !== undefined) selectedSkillFiles[selectedSkillPath] = activeContent;
  const response = await apiFetch(`/api/settings/skills/${encodeURIComponent(selectedSkillId)}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: $("skill-editor-name")?.value.trim() || "skill",
      description: $("skill-editor-description")?.value.trim() || "",
      content: selectedSkillFiles["SKILL.md"] || Object.values(selectedSkillFiles)[0] || "",
      filename: "SKILL.md",
      enabled: $("skill-editor-enabled")?.checked !== false,
      files: selectedSkillFiles,
    }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "保存 Skill 失败。");
    return;
  }
  await loadSkills();
  await editSkill(selectedSkillId);
}

async function loadSkillMarketplace() {
  const container = $("skill-marketplace-list");
  if (!container) return;
  const query = $("skill-marketplace-search")?.value.trim() || "";
  const response = await apiFetch(`/api/settings/skills/marketplace${query ? `?search=${encodeURIComponent(query)}` : ""}`);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    container.innerHTML = '<div class="empty-state compact">Marketplace 暂时不可用。</div>';
    return;
  }
  renderSkillMarketplace(data.skills || []);
}

function showMarketplacePublishForm(sourceName = "") {
  const form = $("marketplace-publish-form");
  const select = $("marketplace-source-skill");
  if (!form || !select) return;
  if (!skillsCache.length) {
    alert("请先导入至少一个 Skill。");
    return;
  }
  select.innerHTML = skillsCache.map((skill) => `<option value="${escapeHtml(skill.name)}">${escapeHtml(skill.name)}</option>`).join("");
  select.value = sourceName || skillsCache[0].name;
  form.classList.remove("hidden");
  form.scrollIntoView({ behavior: "smooth", block: "center" });
}

async function publishMarketplaceSkill(event) {
  event.preventDefault();
  const form = $("marketplace-publish-form");
  const response = await apiFetch("/api/settings/skills/marketplace/publish", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source_skill_name: form.source_skill_name.value,
      marketplace_name: form.marketplace_name.value.trim(),
      description: form.description.value.trim(),
      tags: form.tags.value.split(",").map((tag) => tag.trim()).filter(Boolean),
      version: form.version.value.trim() || "1.0.0",
    }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "发布 Marketplace Skill 失败。");
    return;
  }
  form.reset();
  form.classList.add("hidden");
  await loadSkillMarketplace();
  await openMarketplaceSkill(data.published);
}

function renderSkillMarketplace(skills) {
  const container = $("skill-marketplace-list");
  if (!container) return;
  container.innerHTML = "";
  if (!skills.length) {
    container.innerHTML = '<div class="empty-state compact">暂无 Marketplace Skill。可以先通过 ZIP/GitHub 导入到“我的 Skills”。</div>';
    return;
  }
  for (const skill of skills) {
    const row = document.createElement("button");
    row.type = "button";
    row.className = "marketplace-item";
    const status = skill.is_active === false ? "已停用" : "已发布";
    row.innerHTML = `<strong>${escapeHtml(skill.skill_name)}</strong><span>${escapeHtml(skill.description || "")}</span><small>${escapeHtml([skill.version, `${skill.file_count || 0} 个文件`, status, ...(skill.tags || [])].filter(Boolean).join(" · "))}</small>`;
    row.addEventListener("click", () => openMarketplaceSkill(skill.skill_name));
    container.appendChild(row);
  }
}

async function openMarketplaceSkill(skillName) {
  const detail = $("skill-marketplace-detail");
  if (!detail) return;
  detail.innerHTML = '<div class="empty-state compact">正在加载详情...</div>';
  const response = await apiFetch(`/api/settings/skills/marketplace/${encodeURIComponent(skillName)}`);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    detail.innerHTML = `<div class="empty-state compact">${escapeHtml(data.detail || "加载失败。")}</div>`;
    return;
  }
  const files = data.files || {};
  const isOwner = data.skill.is_owner === true;
  const isAdmin = isAdminUser();
  const canDelete = isOwner || isAdmin;
  const statusButton = isAdmin
    ? `<button id="toggle-marketplace-skill" class="mini-button" type="button">${data.skill.is_active === false ? "启用" : "停用"}</button>`
    : "";
  const deleteButton = canDelete
    ? '<button id="delete-marketplace-skill" class="danger-button" type="button">删除</button>'
    : "";
  detail.innerHTML = `
    <div class="marketplace-detail-head">
      <div><strong>${escapeHtml(data.skill.skill_name)}</strong><span>${escapeHtml(data.skill.description || "")}</span></div>
      <div class="marketplace-detail-actions">
        <button id="install-marketplace-skill" class="primary-button" type="button">安装到我的 Skills</button>
        ${statusButton}
        ${deleteButton}
      </div>
    </div>
    <div class="marketplace-files">${Object.keys(files).sort().map((path) => `<code>${escapeHtml(path)}</code>`).join("")}</div>
    <pre>${escapeHtml((files["SKILL.md"] || files["skill.md"] || "").slice(0, 1800))}</pre>
  `;
  $("install-marketplace-skill")?.addEventListener("click", () => installMarketplaceSkill(data.skill.skill_name));
  $("toggle-marketplace-skill")?.addEventListener("click", () => toggleMarketplaceSkill(data.skill));
  $("delete-marketplace-skill")?.addEventListener("click", () => deleteMarketplaceSkill(data.skill.skill_name));
}

async function installMarketplaceSkill(skillName) {
  const response = await apiFetch(`/api/settings/skills/marketplace/${encodeURIComponent(skillName)}/install`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: true }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "安装 Marketplace Skill 失败。");
    return;
  }
  await loadSkills();
}

async function toggleMarketplaceSkill(skill) {
  const targetActive = skill.is_active === false;
  const action = targetActive ? "启用" : "停用";
  if (!confirm(`确定要${action} Marketplace Skill “${skill.skill_name}”吗？`)) return;
  const response = await apiFetch(`/api/settings/skills/marketplace/${encodeURIComponent(skill.skill_name)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ is_active: targetActive }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || `${action} Marketplace Skill 失败。`);
    return;
  }
  await loadSkillMarketplace();
  await openMarketplaceSkill(skill.skill_name);
}

async function deleteMarketplaceSkill(skillName) {
  if (!confirm(`确定删除 Marketplace Skill “${skillName}”吗？此操作会移除已发布的文件，已安装到其他用户的副本不会受影响。`)) return;
  const response = await apiFetch(`/api/settings/skills/marketplace/${encodeURIComponent(skillName)}`, {
    method: "DELETE",
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    alert(data.detail || "删除 Marketplace Skill 失败。");
    return;
  }
  const detail = $("skill-marketplace-detail");
  if (detail) detail.innerHTML = '<div class="empty-state compact">已删除 Marketplace Skill。</div>';
  await loadSkillMarketplace();
}

async function resetSandbox() {
  const button = $("reset-sandbox");
  const note = $("sandbox-reset-note");
  const confirmed = confirm("Reset current sandbox? This removes the current Daytona/E2B sandbox binding.");
  if (!confirmed) return;

  button.disabled = true;
  const originalText = button.textContent;
  button.textContent = "Resetting...";
  note.textContent = "Resetting sandbox binding...";
  try {
    const response = await apiFetch("/api/settings/sandbox/reset", { method: "POST" });
    const data = await response.json();
    if (!response.ok) {
      throw new Error(data.detail || JSON.stringify(data));
    }
    const sandbox = data.sandbox || {};
    note.textContent = sandbox.sandbox_id
      ? `Reset sandbox ${sandbox.sandbox_id}. Remote delete: ${sandbox.deleted_remote ? "ok" : "unknown"}${sandbox.delete_error ? `, error: ${sandbox.delete_error}` : ""}`
      : "No sandbox binding was found. The next SearchAgent run will create a new sandbox.";
    runtimeSnapshot = null;
    renderRuntimePanels(null);
  } catch (error) {
    note.textContent = `重置失败：${error.message || error}`;
  } finally {
    button.disabled = false;
    button.textContent = originalText;
  }
}

async function restoreAuth() {
  if (!token) {
    showAuthShell();
    return;
  }
  try {
    const response = await apiFetch("/api/auth/me");
    user = await response.json();
    localStorage.setItem(USER_KEY, JSON.stringify(user));
    await bootApp();
  } catch {
    clearAuth();
  }
}

async function bootApp() {
  showAuthenticatedShell();
  ensureTeamPickerUi();
  updateRuntimeViews();
  await loadAgents();
  await loadTeams();
  await loadPersonas();
  await loadProjects();
  await loadSessions();
  await loadPendingApprovals();
  resetWorkspace();
}

on("show-login", "click", () => setAuthMode("login"));
on("show-register", "click", () => setAuthMode("register"));
on("login-form", "submit", async (event) => {
  event.preventDefault();
  await handleAuthSubmit("/api/auth/login", $("login-form"));
});
on("register-form", "submit", async (event) => {
  event.preventDefault();
  await handleAuthSubmit("/api/auth/register", $("register-form"));
});
on("chat-form", "submit", async (event) => {
  event.preventDefault();
  let message = $("message").value.trim();
  if (!message && !pendingAttachments.length) return;
  if (!message && pendingAttachments.length) message = "请分析我上传的图片。";
  $("message").value = "";
  try {
    await submitMessage(message);
  } catch (error) {
    if (error.name !== "AbortError") {
      setStatus("failed");
      appendEvent("client:error", error.message || "request failed", "error");
    }
  }
});
on("agent", "change", () => {
  $("active-agent-label").textContent = agentLabels[$("agent").value] || $("agent").value;
  updateTeamSelectorVisibility();
});
on("persona", "change", (event) => {
  activePersonaPresetId = event.target.value || "";
});
on("team", "change", () => {
  selectedTeamId = $("team").value || null;
  updateTeamPickerVisibility();
});
on("message", "paste", handleImagePaste);
on("add-image", "click", () => $("image-input").click());
on("image-input", "change", (event) => {
  queueImageFiles(event.target.files);
  event.target.value = "";
});
on("home-button", "click", resetWorkspace);
on("new-session", "click", resetWorkspace);
on("create-project", "click", createProject);
on("refresh-status", "click", () => refreshStatus());
on("cancel-run", "click", cancelCurrentRun);
on("resume-run", "click", resumeCurrentSession);
on("logout-button", "click", clearAuth);
on("user-menu-button", "click", () => $("user-menu").classList.toggle("hidden"));
on("open-settings", "click", showSettingsView);
on("back-to-chat", "click", showChatView);
on("show-persona-form", "click", () => {
  resetPersonaForm();
  $("persona-form").classList.remove("hidden");
});
on("cancel-persona-form", "click", () => $("persona-form").classList.add("hidden"));
on("persona-form", "submit", savePersonaForm);
on("refresh-personas", "click", loadPersonas);
on("persona-search", "input", renderPersonaPresets);
document.addEventListener("click", async (event) => {
  const target = event.target.closest("[data-persona-use], [data-persona-edit], [data-persona-delete]");
  if (!target) return;
  const useId = target.dataset.personaUse;
  const editId = target.dataset.personaEdit;
  const deleteId = target.dataset.personaDelete;
  if (useId) {
    activePersonaPresetId = useId;
    renderPersonaPresets();
    showChatView();
  } else if (editId) {
    editPersonaPreset(personaPresets.find((item) => item.id === editId));
  } else if (deleteId && window.confirm("删除这个 Persona？")) {
    await apiFetch(`/api/persona-presets/${encodeURIComponent(deleteId)}`, { method: "DELETE" });
    if (activePersonaPresetId === deleteId) activePersonaPresetId = "";
    await loadPersonas();
  }
});
on("show-llm-form", "click", () => togglePanel("llm-settings-form", "show-llm-form", "收起", "添加模型"));
on("llm-settings-form", "submit", saveLlmSettings);
on("show-mcp-form", "click", () => {
  const form = $("mcp-form");
  if (form.classList.contains("hidden")) {
    resetMcpFormMode();
    form.reset();
    form.enabled.checked = true;
  }
  togglePanel("mcp-form", "show-mcp-form", "收起", "添加 MCP");
});
on("mcp-form", "submit", addMcpServer);
on("show-admin-mcp-form", "click", () => {
  const form = $("admin-mcp-form");
  if (form.classList.contains("hidden")) resetAdminMcpForm();
  togglePanel("admin-mcp-form", "show-admin-mcp-form", "收起", "添加系统 MCP");
});
on("admin-mcp-form", "submit", saveAdminMcpServer);
on("show-skill-form", "click", () => {
  const form = $("skill-form");
  if (form.classList.contains("hidden")) {
    resetSkillFormMode();
    form.reset();
    form.enabled.checked = true;
  }
  togglePanel("skill-form", "show-skill-form", "收起", "导入 Skill");
});
on("skill-form", "submit", importSkill);
on("memory-form", "submit", saveMemory);
on("refresh-memory", "click", loadMemories);
$("memory-search")?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") loadMemories();
});
$("memory-type-filter")?.addEventListener("change", loadMemories);
on("preview-skill-zip", "click", previewSkillZip);
on("preview-github-skill", "click", previewGithubSkill);
on("install-github-skill", "click", installGithubSkill);
on("refresh-skill-marketplace", "click", loadSkillMarketplace);
on("show-marketplace-publish", "click", () => showMarketplacePublishForm());
on("marketplace-publish-form", "submit", publishMarketplaceSkill);
$("skill-marketplace-search")?.addEventListener("keydown", (event) => {
  if (event.key === "Enter") loadSkillMarketplace();
});
on("reset-sandbox", "click", resetSandbox);
on("close-activity-detail", "click", hideActivityDetail);
$("activity-detail-modal")?.addEventListener("click", (event) => {
  if (event.target?.hasAttribute?.("data-close-activity-detail")) hideActivityDetail();
});
window.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    hideActivityDetail();
    hideTeamPicker();
  }
});

setAuthMode("login");
ensureTeamPickerUi();
renderEmptyMessage();
renderEmptyEvents();
renderRuntimePanels(null);
restoreAuth();
