// The page talks to web_app.py: POST a message, then poll the run's events every half second.
// Everything from the agent or a job page is shown with textContent, never as HTML.

const chat = document.getElementById("chat");
const form = document.getElementById("composer");
const input = document.getElementById("message");
const send = document.getElementById("send");
const frame = document.getElementById("dashboard");

async function api(path, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function add(kind, text) {
  const div = document.createElement("div");
  div.className = `msg ${kind}`;
  div.textContent = text;
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
  return div;
}

function step(summary, detail, cls) {
  const div = document.createElement("div");
  div.className = "step";
  if (detail) {
    const details = document.createElement("details");
    const s = document.createElement("summary");
    s.textContent = summary;
    if (cls) s.className = cls;
    const pre = document.createElement("pre");
    pre.textContent = detail;
    details.append(s, pre);
    div.appendChild(details);
  } else {
    div.textContent = summary;
  }
  chat.appendChild(div);
  chat.scrollTop = chat.scrollHeight;
}

function approvalCard(event) {
  const card = document.createElement("div");
  card.className = "approval" + (event.destructive ? " destructive" : "");
  const title = document.createElement("div");
  title.className = "title";
  title.textContent = event.destructive
    ? `The agent wants to ${event.tool.replace("_", " ")}. This cannot be undone.`
    : `The agent wants to run ${event.tool}.`;
  const args = document.createElement("pre");
  args.textContent = JSON.stringify(event.args, null, 2);
  const buttons = document.createElement("div");
  buttons.className = "buttons";
  const yes = document.createElement("button");
  yes.className = "approve";
  yes.textContent = event.destructive ? "Approve delete" : "Approve";
  const no = document.createElement("button");
  no.className = "reject";
  no.textContent = "Reject";
  buttons.append(yes, no);
  card.append(title, args, buttons);
  chat.appendChild(card);
  chat.scrollTop = chat.scrollHeight;

  async function answer(approve) {
    yes.disabled = no.disabled = true;
    try {
      await api(`/api/approvals/${event.id}`, { approve });
      title.textContent += approve ? "  You approved." : "  You rejected.";
    } catch (e) {
      title.textContent += `  ${e.message}`;
    }
    card.classList.add("answered");
  }
  yes.onclick = () => answer(true);
  no.onclick = () => answer(false);
}

function show(event) {
  switch (event.kind) {
    case "user": break; // already shown when sent
    case "llm": step(event.text); break;
    case "tool_call": step(`→ ${event.tool}(${JSON.stringify(event.args)})`); break;
    case "tool_result":
      step(`${event.ok ? "✓" : "✗"} ${event.tool}`, event.result, event.ok ? "ok" : "bad");
      if (event.changed) refreshDashboard();
      break;
    case "approval_needed": approvalCard(event); break;
    case "approval": step(`${event.allowed ? "approved" : "rejected"}: ${event.tool}`); break;
    case "answer": add("agent", event.answer || "(no answer)"); break;
    case "note": add("note", event.text); break;
    case "error": add("error", event.text); break;
  }
}

async function follow(runId) {
  let after = -1;
  for (;;) {
    let data;
    try {
      data = await api(`/api/runs/${runId}/events?after=${after}`);
    } catch (e) {
      add("error", `Lost contact with the page server: ${e.message}`);
      return;
    }
    for (const event of data.events) {
      show(event);
      after = event.n;
    }
    if (data.done) return;
    await new Promise((r) => setTimeout(r, 500));
  }
}

form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const message = input.value.trim();
  if (!message) return;
  send.disabled = true;
  add("user", message);
  input.value = "";
  try {
    const { run_id } = await api("/api/chat", { message });
    await follow(run_id);
  } catch (err) {
    add("error", err.message);
  } finally {
    send.disabled = false;
    input.focus();
  }
});

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    form.requestSubmit();
  }
});

document.querySelectorAll(".example").forEach((b) => {
  b.title = b.textContent;
  b.onclick = () => { input.value = b.textContent; input.focus(); };
});

document.getElementById("reset").onclick = async () => {
  try {
    await api("/api/reset", {});
    chat.replaceChildren();
    add("note", "New conversation. Your saved jobs are still there.");
  } catch (e) {
    add("error", e.message);
  }
};

let refreshing = null;
async function refreshDashboard() {
  if (refreshing) return refreshing;
  refreshing = (async () => {
    try {
      const result = await api("/api/dashboard", {});
      if (!result.ok) add("error", result.error);
    } catch (e) {
      add("error", `Dashboard: ${e.message}`);
    }
    frame.src = `/dashboard?t=${Date.now()}`;
    refreshing = null;
  })();
  return refreshing;
}
document.getElementById("refresh").onclick = refreshDashboard;

async function start() {
  const badges = document.getElementById("badges");
  try {
    const s = await api("/api/status");
    const items = [[`model ${s.model}`, ""]];
    if (s.read_only) items.push(["read-only: changes are refused", "danger"]);
    if (s.offline) items.push(["offline: sample job posts", "warn"]);
    if (!s.has_key) items.push(["no Gemini key: add it to .env", "danger"]);
    for (const [text, cls] of items) {
      const span = document.createElement("span");
      span.className = `badge ${cls}`;
      span.textContent = text;
      badges.appendChild(span);
    }
  } catch (e) {
    add("error", e.message);
  }
  add("agent", "Hi! Paste a job link, or ask me to search jobs, track an application or check your resume match. I'll ask before I change anything.");
  refreshDashboard();
}
start();
