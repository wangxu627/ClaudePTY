"use strict";

/* ============================================================
 * Claude Code PTY Server — Web GUI client
 * Talks to the server's WebSocket at /ws/sessions/{session_id}.
 * The server starts a PTY-backed CLI on connect; we forward typed
 * text to its stdin and stream stdout back as chat bubbles.
 * ============================================================ */

const LS_PROJECTS = "pty_gui_projects";
const LS_SESSIONS = "pty_gui_sessions";
const LS_ACTIVE = "pty_gui_active";

/* ---------- State ---------- */
let projects = [];      // [{ id, name }]
let sessions = [];      // [{ id, projectId, name, history:[], status }]
let activeId = null;
let ws = null;          // WebSocket for the active session
let activeBubble = null; // current streaming assistant bubble element

/* ---------- Persistence ---------- */
function loadState() {
  try {
    projects = JSON.parse(localStorage.getItem(LS_PROJECTS)) || [];
    sessions = JSON.parse(localStorage.getItem(LS_SESSIONS)) || [];
    activeId = localStorage.getItem(LS_ACTIVE) || null;
  } catch (e) {
    projects = []; sessions = []; activeId = null;
  }
  if (projects.length === 0) {
    projects = [{ id: uid(), name: "默认项目" }];
    saveProjects();
  }
  // sanitize
  sessions.forEach(s => { if (!s.history) s.history = []; if (!s.status) s.status = "idle"; });
}
function saveProjects() { localStorage.setItem(LS_PROJECTS, JSON.stringify(projects)); }
function saveSessions() { localStorage.setItem(LS_SESSIONS, JSON.stringify(sessions)); }
function saveActive() { localStorage.setItem(LS_ACTIVE, activeId || ""); }

function uid() {
  return "s-" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36).slice(-4);
}

/* ---------- Utilities ---------- */
function stripAnsi(s) {
  // remove ANSI escape sequences for clean rendering
  return s.replace(/\x1b\[[0-9;?]*[A-Za-z]/g, "").replace(/\x1b[=>]/g, "");
}
function esc(s) {
  return s.replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function wsBase() {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}`;
}
function findSession(id) { return sessions.find(s => s.id === id) || null; }

/* ---------- DOM refs ---------- */
const el = {
  projectList: document.getElementById("project-list"),
  btnNewProject: document.getElementById("btn-new-project"),
  btnNewSession: document.getElementById("btn-new-session"),
  chat: document.getElementById("chat"),
  emptyState: document.getElementById("empty-state"),
  activeName: document.getElementById("active-session-name"),
  activeMeta: document.getElementById("active-session-meta"),
  btnReconnect: document.getElementById("btn-reconnect"),
  btnClear: document.getElementById("btn-clear"),
  input: document.getElementById("input"),
  btnSend: document.getElementById("btn-send"),
  connDot: document.getElementById("conn-status"),
  connLabel: document.getElementById("conn-label"),
  // modal
  modal: document.getElementById("modal"),
  modalTitle: document.getElementById("modal-title"),
  modalClose: document.getElementById("modal-close"),
  modalCancel: document.getElementById("modal-cancel"),
  modalOk: document.getElementById("modal-ok"),
  fieldProject: document.getElementById("field-project"),
  fieldName: document.getElementById("field-name"),
};

/* ============================================================
 * Sidebar rendering
 * ============================================================ */
function renderSidebar() {
  el.projectList.innerHTML = "";
  for (const p of projects) {
    const group = document.createElement("div");
    group.className = "project-group";

    const header = document.createElement("div");
    header.className = "project-header";
    const nameEl = document.createElement("span");
    nameEl.className = "proj-name";
    nameEl.textContent = p.name;
    const count = document.createElement("span");
    count.className = "proj-count";
    const pSessions = sessions.filter(s => s.projectId === p.id);
    count.textContent = pSessions.length ? String(pSessions.length) : "";
    header.appendChild(nameEl);
    header.appendChild(count);
    group.appendChild(header);

    for (const s of pSessions) {
      group.appendChild(renderSessionItem(s));
    }
    el.projectList.appendChild(group);
  }
}

function renderSessionItem(s) {
  const item = document.createElement("div");
  item.className = "session-item" + (s.id === activeId ? " active" : "");
  item.dataset.id = s.id;

  const dot = document.createElement("span");
  dot.className = "s-dot " + (s.status === "live" ? "live" : s.status === "dead" ? "dead" : "");

  const name = document.createElement("span");
  name.className = "s-name";
  name.textContent = s.name || s.id;

  const del = document.createElement("button");
  del.className = "s-del";
  del.textContent = "🗑";
  del.title = "删除会话";
  del.onclick = (e) => { e.stopPropagation(); deleteSession(s.id); };

  item.appendChild(dot);
  item.appendChild(name);
  item.appendChild(del);
  item.onclick = () => selectSession(s.id);
  return item;
}

/* ============================================================
 * Chat rendering
 * ============================================================ */
function renderChat() {
  const s = findSession(activeId);
  // clear (keep empty-state node)
  el.chat.innerHTML = "";
  el.chat.appendChild(el.emptyState);

  if (!s) {
    el.emptyState.style.display = "block";
    el.activeName.textContent = "未选择会话";
    el.activeMeta.textContent = "";
    setComposerEnabled(false);
    el.btnReconnect.disabled = true;
    el.btnClear.disabled = true;
    return;
  }

  el.emptyState.style.display = "none";
  el.activeName.textContent = s.name || s.id;
  el.activeMeta.textContent = s.id;
  setComposerEnabled(s.status === "live");
  el.btnReconnect.disabled = false;
  el.btnClear.disabled = false;

  for (const m of s.history) {
    el.chat.appendChild(buildMessageEl(m));
  }
  scrollChatToBottom();
}

function buildMessageEl(m) {
  const wrap = document.createElement("div");
  wrap.className = "msg " + m.role + (m.error ? " error" : "");
  const label = document.createElement("div");
  label.className = "role-label";
  label.textContent = m.role === "user" ? "你" : m.role === "system" ? "系统" : "CLI";
  const bubble = document.createElement("div");
  bubble.className = "bubble";
  bubble.textContent = m.text;
  wrap.appendChild(label);
  wrap.appendChild(bubble);
  return wrap;
}

function scrollChatToBottom() {
  el.chat.scrollTop = el.chat.scrollHeight;
}

function setComposerEnabled(on) {
  el.input.disabled = !on;
  el.btnSend.disabled = !on;
}

/* ---------- Message helpers ---------- */
function pushHistory(s, msg) {
  s.history.push(msg);
  saveSessions();
}

function appendUserMessage(text) {
  const s = findSession(activeId);
  if (!s) return;
  activeBubble = null; // each turn gets its own assistant bubble
  const msg = { role: "user", text };
  pushHistory(s, msg);
  if (s.id === activeId) {
    el.chat.appendChild(buildMessageEl(msg));
    scrollChatToBottom();
  }
}

function appendAssistantChunk(chunk) {
  const s = findSession(activeId);
  if (!s) return;
  const clean = stripAnsi(chunk);
  if (!clean) return;

  if (!activeBubble) {
    const msg = { role: "assistant", text: "" };
    pushHistory(s, msg);
    activeBubble = buildMessageEl(msg);
    activeBubble.querySelector(".bubble").classList.add("caret");
    if (s.id === activeId) {
      el.chat.appendChild(activeBubble);
    }
  }
  const bubbleEl = activeBubble.querySelector(".bubble");
  const msgObj = s.history[s.history.length - 1];
  msgObj.text += clean;
  bubbleEl.textContent = msgObj.text;
  bubbleEl.classList.add("caret");
  if (s.id === activeId) scrollChatToBottom();
  saveSessions();
}

function finalizeAssistant() {
  if (activeBubble) {
    const b = activeBubble.querySelector(".bubble");
    if (b) b.classList.remove("caret");
    activeBubble = null;
  }
}

function appendSystem(text, isError) {
  const s = findSession(activeId);
  if (!s) return;
  finalizeAssistant();
  const msg = { role: "system", text, error: !!isError };
  pushHistory(s, msg);
  if (s.id === activeId) {
    el.chat.appendChild(buildMessageEl(msg));
    scrollChatToBottom();
  }
}

/* ============================================================
 * WebSocket connection
 * ============================================================ */
function connect() {
  const s = findSession(activeId);
  if (!s) return;
  disconnect(false);

  const url = `${wsBase()}/ws/sessions/${encodeURIComponent(s.id)}`;
  try {
    ws = new WebSocket(url);
  } catch (e) {
    setSessionStatus(s, "dead");
    appendSystem("无法创建连接：" + e, true);
    return;
  }

  ws.onopen = () => {
    setSessionStatus(s, "live");
    setComposerEnabled(true);
    el.btnReconnect.disabled = false;
    appendSystem(`已连接到会话（CLI 已启动）。`);
  };

  ws.onmessage = (ev) => {
    let data = ev.data;
    // server may send JSON control frames (error / system)
    if (typeof data === "string") {
      const t = data.trimStart();
      if (t.startsWith("{") && (t.includes('"type"') || t.startsWith('{"type'))) {
        try {
          const obj = JSON.parse(data);
          if (obj.type === "error") {
            finalizeAssistant();
            appendSystem(obj.message, true);
            return;
          }
          if (obj.type === "system") {
            finalizeAssistant();
            appendSystem(obj.message || "系统消息");
            return;
          }
        } catch (_) { /* fall through to raw text */ }
      }
    }
    appendAssistantChunk(data);
  };

  ws.onclose = () => {
    setSessionStatus(s, "dead");
    setComposerEnabled(false);
    finalizeAssistant();
    if (s.id === activeId) {
      appendSystem("连接已断开。");
    }
  };

  ws.onerror = () => {
    setSessionStatus(s, "dead");
    appendSystem("连接发生错误。", true);
  };
}

function disconnect(notify) {
  if (ws) {
    try { ws.close(); } catch (_) {}
    ws = null;
  }
  if (notify !== false) finalizeAssistant();
}

function setSessionStatus(s, status) {
  s.status = status;
  saveSessions();
  renderSidebar();
  if (s.id === activeId) {
    el.btnReconnect.disabled = false;
  }
}

/* ---------- Sending ---------- */
function sendText() {
  const text = el.input.value;
  if (!text.trim()) return;
  if (!ws || ws.readyState !== WebSocket.OPEN) {
    appendSystem("未连接到会话，无法发送。", true);
    return;
  }
  // forward verbatim but ensure a trailing newline triggers execution
  const payload = text.endsWith("\n") ? text : text + "\n";
  appendUserMessage(text.replace(/\n+$/, ""));
  try {
    ws.send(payload);
  } catch (e) {
    appendSystem("发送失败：" + e, true);
  }
  el.input.value = "";
  el.input.focus();
}

/* ============================================================
 * Session / Project management
 * ============================================================ */
function selectSession(id) {
  if (activeId === id) return;
  activeId = id;
  saveActive();
  finalizeAssistant();
  disconnect(false);
  renderSidebar();
  renderChat();
  const s = findSession(id);
  if (s && s.status !== "live") {
    connect();
  } else if (s && s.status === "live") {
    setComposerEnabled(true);
  }
}

function deleteSession(id) {
  const s = findSession(id);
  if (!s) return;
  if (!confirm(`确定删除会话「${s.name || s.id}」？聊天记录将一并清除。`)) return;
  if (activeId === id) {
    disconnect(false);
    activeId = null;
    saveActive();
  }
  sessions = sessions.filter(x => x.id !== id);
  saveSessions();
  renderSidebar();
  renderChat();
}

function newProject() {
  const name = prompt("项目名称：", "项目 " + (projects.length + 1));
  if (!name) return;
  const p = { id: uid(), name };
  projects.push(p);
  saveProjects();
  renderSidebar();
}

/* ---------- Modal ---------- */
function openModal() {
  el.fieldProject.innerHTML = "";
  for (const p of projects) {
    const opt = document.createElement("option");
    opt.value = p.id; opt.textContent = p.name;
    el.fieldProject.appendChild(opt);
  }
  el.fieldName.value = "";
  el.modal.classList.remove("hidden");
  el.fieldName.focus();
}
function closeModal() { el.modal.classList.add("hidden"); }

function createSessionFromModal() {
  const projectId = el.fieldProject.value;
  const name = el.fieldName.value.trim() || ("会话 " + (sessions.length + 1));
  const s = {
    id: uid(), projectId, name, history: [], status: "idle",
  };
  sessions.push(s);
  saveSessions();
  closeModal();
  activeId = s.id;
  saveActive();
  renderSidebar();
  renderChat();
  connect();
}

/* ============================================================
 * Server health polling
 * ============================================================ */
async function pollServer() {
  try {
    const h = await fetch("/health");
    if (!h.ok) throw new Error("bad");
    const data = await h.json();
    el.connDot.className = "conn-dot ok";
    el.connLabel.textContent = `在线 · ${data.active_sessions} 个活跃会话`;
    // mark live sessions reported by server
    const liveIds = new Set((data.sessions || []));
    let changed = false;
    for (const s of sessions) {
      const reportedLive = liveIds.has(s.id);
      const wsLive = (ws && ws.readyState === WebSocket.OPEN && s.id === activeId);
      const want = (wsLive || reportedLive) ? "live" : (s.status === "live" ? "dead" : s.status);
      if (want !== s.status) { s.status = want; changed = true; }
    }
    if (changed) { saveSessions(); renderSidebar(); }
  } catch (e) {
    el.connDot.className = "conn-dot err";
    el.connLabel.textContent = "服务器离线";
  }
}

/* ============================================================
 * Wiring
 * ============================================================ */
function init() {
  loadState();

  el.btnNewSession.onclick = openModal;
  el.btnNewProject.onclick = newProject;
  el.modalClose.onclick = closeModal;
  el.modalCancel.onclick = closeModal;
  el.modalOk.onclick = createSessionFromModal;
  el.modal.onclick = (e) => { if (e.target === el.modal) closeModal(); };

  el.btnSend.onclick = sendText;
  el.btnClear.onclick = () => {
    const s = findSession(activeId);
    if (!s) return;
    if (!confirm("清空当前会话的聊天记录？")) return;
    s.history = [];
    saveSessions();
    renderChat();
  };
  el.btnReconnect.onclick = () => {
    const s = findSession(activeId);
    if (!s) return;
    connect();
  };

  el.input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendText();
    }
  });

  renderSidebar();
  renderChat();

  // reconnect to last active session on load
  if (activeId && findSession(activeId)) {
    connect();
  }

  pollServer();
  setInterval(pollServer, 5000);
}

document.addEventListener("DOMContentLoaded", init);
