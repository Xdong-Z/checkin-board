const SESSION_KEY = "checkin_my_session";

const nameInput = document.getElementById("name-input");
const timeInput = document.getElementById("time-input");
const form = document.getElementById("checkin-form");
const formActions = document.getElementById("form-actions");
const statusEl = document.getElementById("status");
const totalEl = document.getElementById("total-count");
const submitBtn = document.getElementById("submit-btn");

function nowLocalValue() {
  const d = new Date();
  d.setSeconds(0, 0);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function toInputValue(signedAt) {
  if (!signedAt) return nowLocalValue();
  return signedAt.slice(0, 16);
}

function getSession() {
  try {
    const raw = localStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const data = JSON.parse(raw);
    if (!data?.id || !data?.ownerToken) return null;
    return data;
  } catch {
    return null;
  }
}

function saveSession(item) {
  localStorage.setItem(
    SESSION_KEY,
    JSON.stringify({
      id: item.id,
      ownerToken: item.ownerToken,
      name: item.name,
      signedAt: item.signedAt,
    })
  );
}

function clearSession() {
  localStorage.removeItem(SESSION_KEY);
}

function setStatus(message, isError = false) {
  statusEl.textContent = message;
  statusEl.classList.toggle("error", isError);
}

function setMode(mode) {
  // mode: create | view | edit
  if (mode === "create") {
    nameInput.readOnly = false;
    timeInput.readOnly = false;
    formActions.innerHTML =
      '<button type="submit" class="btn-primary" id="submit-btn">确认入座</button>';
    return;
  }
  if (mode === "view") {
    nameInput.readOnly = true;
    timeInput.readOnly = true;
    formActions.innerHTML = `
      <button type="button" class="btn-primary" id="edit-btn">更改</button>
      <button type="button" class="btn-ghost danger" id="cancel-btn">取消入座</button>
    `;
    bindOwnerActions();
    return;
  }
  if (mode === "edit") {
    nameInput.readOnly = false;
    timeInput.readOnly = false;
    formActions.innerHTML = `
      <button type="submit" class="btn-primary" id="submit-btn">保存更改</button>
      <button type="button" class="btn-ghost" id="undo-edit-btn">放弃</button>
    `;
    document.getElementById("undo-edit-btn").addEventListener("click", () => {
      const session = getSession();
      if (session) {
        nameInput.value = session.name || "";
        timeInput.value = toInputValue(session.signedAt);
      }
      setMode("view");
      setStatus("已放弃更改");
    });
  }
}

function bindOwnerActions() {
  document.getElementById("edit-btn")?.addEventListener("click", () => {
    setMode("edit");
    setStatus("可修改姓名与时间");
  });
  document.getElementById("cancel-btn")?.addEventListener("click", async () => {
    if (!confirm("确认取消入座？取消后可重新登记。")) return;
    const session = getSession();
    if (!session) return;
    try {
      const res = await fetch(`/api/checkins/${session.id}`, {
        method: "DELETE",
        headers: {
          "Content-Type": "application/json",
          "X-Owner-Token": session.ownerToken,
        },
        body: JSON.stringify({ ownerToken: session.ownerToken }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        setStatus(data.error || "取消失败", true);
        return;
      }
      clearSession();
      nameInput.value = "";
      timeInput.value = nowLocalValue();
      setMode("create");
      totalEl.textContent = String(data.count);
      setStatus("已取消入座");
    } catch {
      setStatus("网络异常，请稍后重试", true);
    }
  });
}

async function refreshCount() {
  try {
    const res = await fetch("/api/stats");
    const data = await res.json();
    if (data.ok) totalEl.textContent = String(data.count);
  } catch {
    // next poll
  }
}

async function syncMine() {
  const session = getSession();
  if (!session) {
    setMode("create");
    return;
  }
  try {
    const q = new URLSearchParams({
      id: session.id,
      ownerToken: session.ownerToken,
    });
    const res = await fetch(`/api/mine?${q}`);
    const data = await res.json();
    if (res.status === 404 || !data.ok) {
      clearSession();
      nameInput.value = "";
      timeInput.value = nowLocalValue();
      setMode("create");
      if (typeof data.count === "number") totalEl.textContent = String(data.count);
      setStatus("本地记录已失效（可能已被管理员删除），可重新入座");
      return;
    }
    saveSession(data.item);
    nameInput.value = data.item.name;
    timeInput.value = toInputValue(data.item.signedAt);
    totalEl.textContent = String(data.count);
    // keep edit mode if user is editing
    const editing = !nameInput.readOnly && formActions.querySelector("#undo-edit-btn");
    if (!editing) setMode("view");
  } catch {
    // keep last known UI
  }
}

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const name = nameInput.value.trim();
  const signedAt = timeInput.value;
  if (!name) {
    setStatus("请输入姓名", true);
    return;
  }
  if (!signedAt) {
    setStatus("请选择时间", true);
    return;
  }

  const session = getSession();
  const editing = Boolean(session && formActions.querySelector("#undo-edit-btn"));
  const button = formActions.querySelector("#submit-btn");
  if (button) button.disabled = true;
  setStatus(editing ? "保存中…" : "提交中…");

  try {
    if (editing) {
      const res = await fetch(`/api/checkins/${session.id}`, {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          "X-Owner-Token": session.ownerToken,
        },
        body: JSON.stringify({
          name,
          signedAt,
          ownerToken: session.ownerToken,
        }),
      });
      const data = await res.json();
      if (!res.ok || !data.ok) {
        setStatus(data.error || "保存失败", true);
        return;
      }
      saveSession(data.item);
      totalEl.textContent = String(data.count);
      setMode("view");
      setStatus("已更新");
      return;
    }

    const res = await fetch("/api/checkin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, signedAt }),
    });
    const data = await res.json();
    if (!res.ok || !data.ok) {
      setStatus(data.error || "入座失败", true);
      return;
    }
    saveSession(data.item);
    totalEl.textContent = String(data.count);
    nameInput.value = data.item.name;
    timeInput.value = toInputValue(data.item.signedAt);
    setMode("view");
    setStatus("入座成功");
  } catch {
    setStatus("网络异常，请稍后重试", true);
  } finally {
    const btn = formActions.querySelector("#submit-btn");
    if (btn) btn.disabled = false;
  }
});

timeInput.value = nowLocalValue();
setMode("create");
refreshCount();
syncMine();
setInterval(() => {
  refreshCount();
  syncMine();
}, 5000);
