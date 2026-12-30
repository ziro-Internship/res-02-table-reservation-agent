(() => {
  const STORAGE_KEY = "res02_webchat_session_v1";
  const messagesEl = document.getElementById("messages");
  const formEl = document.getElementById("chat-form");
  const inputEl = document.getElementById("message-input");
  const sendBtn = document.getElementById("send-btn");
  const typingEl = document.getElementById("typing-indicator");
  const errorBannerEl = document.getElementById("error-banner");
  const errorTextEl = document.getElementById("error-text");
  const retryBtn = document.getElementById("retry-btn");
  const newChatBtn = document.getElementById("new-chat-btn");

  let lastFailedMessage = null;
  let sessionId = getOrCreateSessionId();
  let activeRestaurantName = "Restaurant Concierge";

  function getOrCreateSessionId() {
    let saved = sessionStorage.getItem(STORAGE_KEY);
    if (!saved) {
      const rand = Math.random().toString(36).slice(2, 10);
      saved = `web_${Date.now().toString(36)}_${rand}`;
      sessionStorage.setItem(STORAGE_KEY, saved);
    }
    return saved;
  }

  function formatNow() {
    return new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  }

  function appendMessage(role, text) {
    const row = document.createElement("div");
    row.className = `msg-row ${role}`;

    const avatar = document.createElement("div");
    avatar.className = "avatar";
    avatar.textContent = role === "user" ? "You" : "AI";

    const body = document.createElement("div");
    const bubble = document.createElement("div");
    bubble.className = "bubble";
    bubble.textContent = text;

    const ts = document.createElement("div");
    ts.className = "timestamp";
    ts.textContent = formatNow();

    body.appendChild(bubble);
    body.appendChild(ts);
    row.appendChild(avatar);
    row.appendChild(body);
    messagesEl.appendChild(row);
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function setStatusBadge(status) {
    const statusEl = document.getElementById("sum-status");
    statusEl.textContent = "";
    const badge = document.createElement("span");
    badge.className = "badge";
    if (status === "pending_approval") {
      badge.classList.add("badge-pending");
      badge.textContent = "Pending manager approval";
    } else if (status === "rejected") {
      badge.classList.add("badge-rejected");
      badge.textContent = "Not confirmed";
    } else if (status === "confirmed") {
      badge.classList.add("badge-confirmed");
      badge.textContent = "Confirmed";
    } else {
      badge.classList.add("badge-neutral");
      badge.textContent = "In conversation";
    }
    statusEl.appendChild(badge);
  }

  function updateSummaryFromPayload(data) {
    if (data.restaurant_name) {
      document.getElementById("sum-restaurant").textContent = data.restaurant_name;
    }
    const booking = data.booking_summary;
    if (booking && typeof booking === "object") {
      if (booking.date) document.getElementById("sum-date").textContent = booking.date;
      if (booking.time) document.getElementById("sum-time").textContent = booking.time;
      if (booking.party_size) document.getElementById("sum-guests").textContent = String(booking.party_size);
      if (booking.section) document.getElementById("sum-section").textContent = booking.section;
    }
    if (data.status === "pending_approval") {
      setStatusBadge("pending_approval");
    } else if (data.status === "rejected") {
      setStatusBadge("rejected");
    } else if (booking && booking.confirmed === true) {
      setStatusBadge("confirmed");
    }
  }

  function showError(msg) {
    errorTextEl.textContent = msg;
    errorBannerEl.classList.remove("hidden");
  }

  function hideError() {
    errorBannerEl.classList.add("hidden");
    errorTextEl.textContent = "";
  }

  async function loadPublicConfig() {
    try {
      const resp = await fetch("/api/v1/config");
      if (!resp.ok) throw new Error("Failed to load config");
      const cfg = await resp.json();
      activeRestaurantName = cfg.restaurant_name || activeRestaurantName;
      document.getElementById("restaurant-name").textContent = activeRestaurantName;
      document.getElementById("sum-restaurant").textContent = activeRestaurantName;
      document.getElementById("restaurant-meta").textContent =
        `${cfg.opening_hours || ""} • Sections: ${(cfg.sections || []).join(", ")}`;
      appendMessage(
        "agent",
        `Welcome to ${activeRestaurantName}! I can help you check table availability, book a table, or modify/cancel a reservation.`
      );
    } catch {
      document.getElementById("restaurant-meta").textContent = "Reservation Assistant";
      appendMessage(
        "agent",
        "Welcome! I can help you check table availability, book a table, or modify/cancel a reservation."
      );
    }
  }

  async function sendMessage(text) {
    const cleaned = text.trim();
    if (!cleaned || cleaned.length > 4000) {
      showError("Please enter a message between 1 and 4000 characters.");
      return;
    }

    hideError();
    lastFailedMessage = null;
    appendMessage("user", cleaned);
    inputEl.value = "";
    sendBtn.disabled = true;
    typingEl.classList.remove("hidden");

    try {
      const resp = await fetch("/api/v1/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          sender_id: sessionId,
          thread_id: sessionId,
          message: cleaned,
        }),
      });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        throw new Error(data.detail || "Unable to reach the reservation assistant.");
      }
      const reply = data.response || data.reply || "I received your message.";
      appendMessage("agent", reply);
      updateSummaryFromPayload(data);
    } catch (err) {
      lastFailedMessage = cleaned;
      showError(err.message || "Network error. Please try again.");
    } finally {
      typingEl.classList.add("hidden");
      sendBtn.disabled = false;
      inputEl.focus();
    }
  }

  formEl.addEventListener("submit", (e) => {
    e.preventDefault();
    sendMessage(inputEl.value);
  });

  inputEl.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage(inputEl.value);
    }
  });

  retryBtn.addEventListener("click", () => {
    if (lastFailedMessage) {
      sendMessage(lastFailedMessage);
    }
  });

  newChatBtn.addEventListener("click", () => {
    sessionStorage.removeItem(STORAGE_KEY);
    sessionId = getOrCreateSessionId();
    messagesEl.textContent = "";
    hideError();
    setStatusBadge("neutral");
    appendMessage(
      "agent",
      `Started a new session for ${activeRestaurantName}. How can I help you today?`
    );
  });

  document.querySelectorAll(".chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const prompt = btn.getAttribute("data-prompt");
      if (prompt) sendMessage(prompt);
    });
  });

  loadPublicConfig();
})();
