const TOKEN_KEY = "checkin_admin_token";

const loginPanel = document.getElementById("login-panel");
const dashboard = document.getElementById("dashboard");
const loginForm = document.getElementById("login-form");
const passwordInput = document.getElementById("password-input");
const loginStatus = document.getElementById("login-status");
const dashStatus = document.getElementById("dash-status");
const adminCount = document.getElementById("admin-count");
const tbody = document.getElementById("checkin-tbody");
const refreshSelect = document.getElementById("refresh-interval");
const refreshBtn = document.getElementById("refresh-btn");
const resetBtn = document.getElementById("reset-btn");
const logoutBtn = document.getElementById("logout-btn");

let refreshTimer = null;

function getToken() {
  return localStorage.getItem(TOKEN_KEY) || "";
}

function setToken(token) {
  localStorage.setItem(TOKEN_KEY, token);
}

function clearToken() {
  localStorage.removeItem(TOKEN_KEY);
}

function setLoginStatus(message, isError = false) {
  loginStatus.textContent = message;
  loginStatus.classList.toggle("error", isError);
}

function setDashStatus(message, isError = false) {
  dashStatus.textContent = message;
  dashStatus.classList.toggle("error", isError);
}

function showDashboard() {
  loginPanel.classList.add("hidden");
  dashboard.classList.remove("hidden");
}

function showLogin() {
  dashboard.classList.add("hidden");
  loginPanel.classList.remove("hidden");
  stopRefresh();
}

function authHeaders() {
  return {
    "Content-Type": "application/json",
    Authorization: `Bearer ${getToken()}`,
  };
}

function toInputValue(signedAt) {
  if (!signedAt) return "";
  return signedAt.slice(0, 16);
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.replace("T", " ");
  return d.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
}

function escapeHtml(text) {
  return String(text)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function renderRows(items) {
  if (!items.length) {
    tbody.innerHTML =
      '<tr class="empty-row"><td colspan="3">暂无入座记录</td></tr>';
    return;
  }

  tbody.innerHTML = items
    .map(
      (item) => `
      <tr data-id="${item.id}">
        <td class="name-cell">${escapeHtml(item.name)}</td>
        <td class="time-cell" data-iso="${escapeHtml(item.signedAt)}">${escapeHtml(
        formatTime(item.signedAt)
      )}</td>
        <td>
          <div class="row-actions">
            <button type="button" class="btn-tiny" data-action="edit">修改</button>
            <button type="button" class="btn-tiny danger" data-action="delete">删除</button>
          </div>
        </td>
      </tr>`
    )
    .join("");
}

async function fetchList({ silent = false } = {}) {
  try {
    const res = await fetch("/api/checkins", { headers: authHeaders() });
    const data = await res.json();
    if (res.status === 401) {
      clearToken();
      showLogin();
      setLoginStatus("会话已过期，请重新登录", true);
      return;
    }
    if (!res.ok || !data.ok) {
      if (!silent) setDashStatus(data.error || "加载失败", true);
      return;
    }
    adminCount.textContent = String(data.count);
    renderRows(data.items);
    if (!silent) setDashStatus("");
  } catch {
    if (!silent) setDashStatus("网络异常", true);
  }
}

function stopRefresh() {
  if (refreshTimer) {
    clearInterval(refreshTimer);
    refreshTimer = null;
  }
}

function applyRefreshInterval() {
  stopRefresh();
  const ms = Number(refreshSelect.value);
  if (ms > 0) {
    refreshTimer = setInterval(() => fetchList({ silent: true }), ms);
  }
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  setLoginStatus("验证中…");
  try {
    const res = await fetch("/api/admin/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: passwordInput.value }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      setLoginStatus(data.error || "登录失败", true);
      return;
    }
    setToken(data.token);
    passwordInput.value = "";
    setLoginStatus("");
    showDashboard();
    await fetchList();
    applyRefreshInterval();
  } catch {
    setLoginStatus("网络异常", true);
  }
});

refreshBtn.addEventListener("click", () => fetchList());
refreshSelect.addEventListener("change", applyRefreshInterval);

resetBtn.addEventListener("click", async () => {
  if (!confirm("确认清空全部入座记录？清空后所有人可重新登记。")) return;
  try {
    const res = await fetch("/api/admin/reset", {
      method: "POST",
      headers: authHeaders(),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      setDashStatus(data.error || "重置失败", true);
      return;
    }
    adminCount.textContent = "0";
    renderRows([]);
    setDashStatus("已全部重置");
  } catch {
    setDashStatus("网络异常", true);
  }
});

logoutBtn.addEventListener("click", async () => {
  try {
    await fetch("/api/admin/logout", {
      method: "POST",
      headers: authHeaders(),
    });
  } catch {
    // ignore
  }
  clearToken();
  showLogin();
  setLoginStatus("已退出");
});

tbody.addEventListener("click", async (event) => {
  const btn = event.target.closest("button[data-action]");
  if (!btn) return;
  const row = btn.closest("tr");
  const id = row?.dataset.id;
  if (!id) return;
  const action = btn.dataset.action;

  if (action === "delete") {
    if (!confirm("确认删除该记录？删除后该姓名可再次入座。")) return;
    try {
      const res = await fetch(`/api/checkins/${id}`, {
        method: "DELETE",
        headers: authHeaders(),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        setDashStatus(data.error || "删除失败", true);
        return;
      }
      setDashStatus("已删除");
      await fetchList({ silent: true });
    } catch {
      setDashStatus("网络异常", true);
    }
    return;
  }

  if (action === "edit") {
    const nameCell = row.querySelector(".name-cell");
    const timeCell = row.querySelector(".time-cell");
    const currentName = nameCell.textContent;
    const iso = timeCell.dataset.iso || "";
    nameCell.innerHTML = `<input class="edit-input" data-field="name" value="${escapeHtml(currentName)}" />`;
    timeCell.innerHTML = `<input class="edit-input edit-time" data-field="time" type="datetime-local" value="${escapeHtml(
      toInputValue(iso)
    )}" />`;
    row.querySelector(".row-actions").innerHTML = `
      <button type="button" class="btn-tiny" data-action="save">保存</button>
      <button type="button" class="btn-tiny" data-action="cancel">取消</button>
    `;
    return;
  }

  if (action === "cancel") {
    await fetchList({ silent: true });
    return;
  }

  if (action === "save") {
    const name = (row.querySelector('input[data-field="name"]')?.value || "").trim();
    const signedAt = row.querySelector('input[data-field="time"]')?.value || "";
    if (!name) {
      setDashStatus("姓名不能为空", true);
      return;
    }
    if (!signedAt) {
      setDashStatus("时间不能为空", true);
      return;
    }
    try {
      const res = await fetch(`/api/checkins/${id}`, {
        method: "PATCH",
        headers: authHeaders(),
        body: JSON.stringify({ name, signedAt }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        setDashStatus(data.error || "修改失败", true);
        return;
      }
      setDashStatus("已更新");
      await fetchList({ silent: true });
    } catch {
      setDashStatus("网络异常", true);
    }
  }
});

(async function boot() {
  if (!getToken()) return;
  showDashboard();
  await fetchList();
  applyRefreshInterval();
})();
