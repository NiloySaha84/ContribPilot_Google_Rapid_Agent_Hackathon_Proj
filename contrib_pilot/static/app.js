const messagesEl = document.getElementById("messages");
const form = document.getElementById("chat-form");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const newChatBtn = document.getElementById("new-chat");
const gitlabLoginBtn = document.getElementById("gitlab-login");
const gitlabLoginLabel = document.getElementById("gitlab-login-label");

const TOOL_LABELS = {
  recommend_contribution_issues: "Finding beginner-friendly issues",
  gitlab_search: "Searching GitLab",
  get_issue: "Reading issue details",
  read_project_files: "Reading repository files",
  get_mcp_server_version: "Checking MCP server",
};

let sessionId = crypto.randomUUID();
let busy = false;
let oauthLoginUrl = "";

async function initGitLabAuth() {
  try {
    const configResp = await fetch("/api/config");
    if (configResp.ok) {
      const config = await configResp.json();
      oauthLoginUrl = config.oauth_login_url || "";
      if (oauthLoginUrl) gitlabLoginBtn.href = oauthLoginUrl;
    }
  } catch {
    /* config endpoint down — button keeps its default href */
  }

  await refreshGitLabAuthStatus();
  window.setInterval(refreshGitLabAuthStatus, 30000);
}

async function refreshGitLabAuthStatus() {
  try {
    const resp = await fetch("/api/gitlab-auth/status");
    if (!resp.ok) return;
    const status = await resp.json();
    const connected = Boolean(status.authenticated);
    gitlabLoginBtn.classList.toggle("connected", connected);
    gitlabLoginLabel.textContent = connected ? "GitLab connected" : "Connect GitLab";
    gitlabLoginBtn.title = connected
      ? "GitLab is connected. Click to re-authenticate if needed."
      : "Log in with GitLab so ContribPilot can search issues and read repos";
    if (!oauthLoginUrl && status.login_url) {
      oauthLoginUrl = status.login_url.startsWith("http")
        ? status.login_url
        : new URL(status.login_url, window.location.origin).href;
      gitlabLoginBtn.href = oauthLoginUrl;
    }
  } catch {
    /* network blip — status chip will retry on the interval */
  }
}

function toolLabel(name) {
  return TOOL_LABELS[name] || name.replace(/_/g, " ");
}

function clearWelcome() {
  const w = messagesEl.querySelector(".welcome");
  if (w) w.remove();
}

function scrollDown() {
  messagesEl.scrollTop = messagesEl.scrollHeight;
}

function addMessage(role) {
  const msg = document.createElement("div");
  msg.className = `msg msg--${role === "user" ? "user" : "bot"}`;

  const avatar = document.createElement("div");
  avatar.className = "msg__avatar";
  avatar.textContent = role === "user" ? "You" : "◆";

  const bubble = document.createElement("div");
  bubble.className = "bubble";

  msg.appendChild(avatar);
  msg.appendChild(bubble);
  messagesEl.appendChild(msg);
  scrollDown();
  return bubble;
}

function setTyping(bubble) {
  bubble.innerHTML = '<div class="typing"><span></span><span></span><span></span></div>';
}

function renderMarkdown(bubble, text) {
  bubble.innerHTML = marked.parse(text);
}

async function sendMessage(text) {
  if (busy || !text.trim()) return;
  busy = true;
  sendBtn.disabled = true;
  clearWelcome();

  const userBubble = addMessage("user");
  userBubble.textContent = text;

  const botBubble = addMessage("bot");
  setTyping(botBubble);

  const toolsBar = document.createElement("div");
  toolsBar.className = "tools";
  botBubble.parentElement.appendChild(toolsBar);
  const toolChips = {};

  let answer = "";
  let started = false;

  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, session_id: sessionId }),
    });

    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split("\n\n");
      buffer = chunks.pop();

      for (const chunk of chunks) {
        const line = chunk.split("\n").find((l) => l.startsWith("data: "));
        if (!line) continue;
        const event = JSON.parse(line.slice(6));

        if (event.type === "tool") {
          if (!toolChips[event.name]) {
            const chip = document.createElement("span");
            chip.className = "tool-chip";
            chip.innerHTML = `<span class="dot"></span>${toolLabel(event.name)}`;
            toolsBar.appendChild(chip);
            toolChips[event.name] = chip;
          }
        } else if (event.type === "tool_done") {
          if (toolChips[event.name]) toolChips[event.name].classList.add("done");
        } else if (event.type === "text") {
          if (!started) {
            started = true;
            botBubble.innerHTML = "";
          }
          answer += event.delta;
          renderMarkdown(botBubble, answer);
          scrollDown();
        } else if (event.type === "error") {
          botBubble.innerHTML = `<span class="error-text">⚠ ${event.message}</span>`;
        }
      }
    }

    if (!answer && !botBubble.querySelector(".error-text")) {
      botBubble.innerHTML = '<span class="error-text">No response received.</span>';
    }
  } catch (err) {
    botBubble.innerHTML = `<span class="error-text">⚠ ${err.message}</span>`;
  } finally {
    Object.values(toolChips).forEach((c) => c.classList.add("done"));
    busy = false;
    sendBtn.disabled = false;
    input.focus();
    scrollDown();
  }
}

form.addEventListener("submit", (e) => {
  e.preventDefault();
  const text = input.value;
  input.value = "";
  input.style.height = "auto";
  sendMessage(text);
});

input.addEventListener("input", () => {
  input.style.height = "auto";
  input.style.height = Math.min(input.scrollHeight, 180) + "px";
});

input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    form.requestSubmit();
  }
});

messagesEl.addEventListener("click", (e) => {
  const chip = e.target.closest(".chip");
  if (chip) sendMessage(chip.textContent);
});

newChatBtn.addEventListener("click", () => {
  sessionId = crypto.randomUUID();
  messagesEl.innerHTML = `
    <div class="welcome">
      <div class="welcome__icon">◆</div>
      <h2>Let's find your first contribution</h2>
      <p>Tell me your skills and experience, and I'll match you with beginner-friendly GitLab issues, read the repo, and draft an implementation plan.</p>
      <div class="suggestions">
        <button class="chip">I know Python. Find me some open source projects to contribute</button>
        <button class="chip">I'm a beginner in JavaScript and Docker — what should I work on?</button>
        <button class="chip">Find good first issues for someone who knows React</button>
      </div>
    </div>`;
});

gitlabLoginBtn.addEventListener("click", () => {
  // User opens OAuth in a new tab — poll status when they come back.
  window.setTimeout(refreshGitLabAuthStatus, 2000);
  window.setTimeout(refreshGitLabAuthStatus, 8000);
});

initGitLabAuth();
input.focus();
