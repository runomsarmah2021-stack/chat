const ROLE = document.body.dataset.role;
let CURRENT_CONV_ID = document.body.dataset.conversationId
  ? parseInt(document.body.dataset.conversationId, 10)
  : null;

const socket = io({ transports: ["websocket", "polling"] });

const messagesEl = document.getElementById("messages");
const form = document.getElementById("composer");
const textInput = document.getElementById("textInput");
const photoBtn = document.getElementById("photoBtn");
const photoInput = document.getElementById("photoInput");
const attachBtn = document.getElementById("attachBtn");
const fileInput = document.getElementById("fileInput");
const micBtn = document.getElementById("micBtn");
const typingIndicator = document.getElementById("typingIndicator");
const chatTitle = document.getElementById("chatTitle");
const backBtn = document.getElementById("backBtn");
const sidebar = document.getElementById("sidebar");

function scrollToBottom() {
  if (messagesEl) messagesEl.scrollTop = messagesEl.scrollHeight;
}

function fmtTime(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function genTempId() {
  return "t" + Date.now() + "_" + Math.random().toString(36).slice(2, 8);
}

document.querySelectorAll("[data-time]").forEach((el) => {
  el.textContent = fmtTime(el.dataset.time);
});

function tickSymbol(status) {
  if (status === "read") return "✓✓";
  if (status === "delivered") return "✓✓";
  return "✓";
}

function renderMessage(m, tempId) {
  const bubble = document.createElement("div");
  bubble.className = "bubble " + (m.sender === ROLE ? "me" : "them");
  bubble.dataset.id = m.id || "";
  if (tempId) bubble.dataset.tempId = tempId;

  if (m.type === "text") {
    const text = document.createElement("div");
    text.className = "text";
    text.textContent = m.content;
    bubble.appendChild(text);
  } else if (m.type === "image") {
    const img = document.createElement("img");
    img.className = "photo";
    img.src = m.content;
    bubble.appendChild(img);
  } else if (m.type === "file") {
    const a = document.createElement("a");
    a.className = "file-card";
    a.href = m.content;
    a.download = m.file_name || "file";
    a.innerHTML = `<span class="file-icon">📄</span><span class="file-name"></span>`;
    a.querySelector(".file-name").textContent = m.file_name || "file";
    bubble.appendChild(a);
  } else if (m.type === "voice") {
    const audio = document.createElement("audio");
    audio.controls = true;
    audio.src = m.content;
    bubble.appendChild(audio);
  }

  const meta = document.createElement("div");
  meta.className = "bubble-meta";
  const time = document.createElement("span");
  time.className = "bubble-time";
  time.textContent = fmtTime(m.time);
  meta.appendChild(time);

  if (m.sender === ROLE) {
    const ticks = document.createElement("span");
    ticks.className = "ticks " + m.status;
    ticks.dataset.status = m.status;
    ticks.textContent = tickSymbol(m.status);
    meta.appendChild(ticks);
  }
  bubble.appendChild(meta);

  messagesEl.appendChild(bubble);
  scrollToBottom();
}

function joinConversation(id) {
  if (CURRENT_CONV_ID) {
    socket.emit("leave_conversation", { conversation_id: CURRENT_CONV_ID });
  }
  CURRENT_CONV_ID = id;
  document.body.dataset.conversationId = id;
  socket.emit("join_conversation", { conversation_id: id });
}

// Initial join
if (CURRENT_CONV_ID) joinConversation(CURRENT_CONV_ID);

// ---------- Teacher: contact switching ----------
if (ROLE === "teacher") {
  document.querySelectorAll(".contact").forEach((el) => {
    el.addEventListener("click", () => {
      const convId = parseInt(el.dataset.conversationId, 10);
      const name = el.querySelector(".contact-name").textContent;

      document.querySelectorAll(".contact").forEach((c) => c.classList.remove("active"));
      el.classList.add("active");

      const badge = el.querySelector(".unread-badge");
      if (badge) badge.remove();

      chatTitle.textContent = name;

      fetch(`/api/conversation/${convId}/messages`)
        .then((r) => r.json())
        .then((data) => {
          messagesEl.innerHTML = "";
          data.messages.forEach(renderMessage);
          joinConversation(convId);
          if (window.innerWidth <= 820) {
            document.body.dataset.mobileView = "chat";
          }
        });
    });
  });

  if (backBtn) {
    backBtn.addEventListener("click", () => {
      document.body.dataset.mobileView = "list";
    });
  }
}

// ---------- Incoming events ----------
socket.on("new_message", (m) => {
  if (m.sender === ROLE && m.temp_id) {
    const localBubble = document.querySelector(`.bubble[data-temp-id="${m.temp_id}"]`);
    if (localBubble) {
      localBubble.dataset.id = m.id;
      delete localBubble.dataset.tempId;
      const ticks = localBubble.querySelector(".ticks");
      if (ticks) {
        ticks.className = "ticks " + m.status;
        ticks.textContent = tickSymbol(m.status);
      }
      if (m.type === "image") {
        const img = localBubble.querySelector(".photo");
        if (img) img.src = m.content;
      }
      return;
    }
  }

  if (m.conversation_id === CURRENT_CONV_ID) {
    renderMessage(m);
    if (m.sender !== ROLE) {
      socket.emit("join_conversation", { conversation_id: CURRENT_CONV_ID });
    }
  } else if (ROLE === "teacher") {
    const contact = document.querySelector(`.contact[data-conversation-id="${m.conversation_id}"]`);
    if (contact) {
      let badge = contact.querySelector(".unread-badge");
      if (!badge) {
        badge = document.createElement("span");
        badge.className = "unread-badge";
        contact.querySelector(".contact-bottom").appendChild(badge);
        badge.textContent = "1";
      } else {
        badge.textContent = (parseInt(badge.textContent, 10) || 0) + 1;
      }
      const preview = contact.querySelector(".contact-preview");
      if (preview) {
        preview.textContent = m.type === "text" ? m.content.slice(0, 40)
          : m.type === "image" ? "📷 Photo"
          : m.type === "file" ? "📄 File" : "🎤 Voice note";
      }
    }
  }
});

socket.on("read_receipt", (data) => {
  if (data.conversation_id !== CURRENT_CONV_ID) return;
  document.querySelectorAll(".bubble.me .ticks").forEach((el) => {
    el.className = "ticks read";
    el.textContent = "✓✓";
  });
});

let typingTimeout;
socket.on("typing", (data) => {
  if (data.conversation_id !== CURRENT_CONV_ID) return;
  typingIndicator.hidden = false;
  clearTimeout(typingTimeout);
  typingTimeout = setTimeout(() => {
    typingIndicator.hidden = true;
  }, 2000);
});

// ---------- Composer ----------
if (form) {
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = textInput.value.trim();
    if (!text || !CURRENT_CONV_ID) return;
    const tempId = genTempId();
    renderMessage({
      id: null, conversation_id: CURRENT_CONV_ID, sender: ROLE,
      type: "text", content: text, file_name: null,
      status: "sent", time: new Date().toISOString(),
    }, tempId);
    socket.emit("send_message", { conversation_id: CURRENT_CONV_ID, type: "text", text, temp_id: tempId });
    textInput.value = "";
  });

  let typingSent = false;
  textInput.addEventListener("input", () => {
    if (!CURRENT_CONV_ID) return;
    if (!typingSent) {
      socket.emit("typing", { conversation_id: CURRENT_CONV_ID });
      typingSent = true;
      setTimeout(() => (typingSent = false), 1500);
    }
  });
}

if (photoBtn) {
  photoBtn.addEventListener("click", () => photoInput.click());
  photoInput.addEventListener("change", () => {
    const file = photoInput.files[0];
    if (!file || !CURRENT_CONV_ID) return;
    const reader = new FileReader();
    reader.onload = () => {
      const tempId = genTempId();
      renderMessage({
        id: null, conversation_id: CURRENT_CONV_ID, sender: ROLE,
        type: "image", content: reader.result, file_name: null,
        status: "sent", time: new Date().toISOString(),
      }, tempId);
      socket.emit("send_message", {
        conversation_id: CURRENT_CONV_ID, type: "image", image: reader.result, temp_id: tempId,
      });
    };
    reader.readAsDataURL(file);
    photoInput.value = "";
  });
}

if (attachBtn) {
  attachBtn.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", () => {
    const file = fileInput.files[0];
    if (!file || !CURRENT_CONV_ID) return;
    if (file.size > 8 * 1024 * 1024) {
      alert("File is too large (max 8MB).");
      fileInput.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const tempId = genTempId();
      renderMessage({
        id: null, conversation_id: CURRENT_CONV_ID, sender: ROLE,
        type: "file", content: reader.result, file_name: file.name,
        status: "sent", time: new Date().toISOString(),
      }, tempId);
      socket.emit("send_message", {
        conversation_id: CURRENT_CONV_ID, type: "file",
        file: reader.result, file_name: file.name, temp_id: tempId,
      });
    };
    reader.readAsDataURL(file);
    fileInput.value = "";
  });
}

// ---------- Voice notes ----------
if (micBtn) {
  let mediaRecorder = null;
  let chunks = [];
  let recording = false;

  micBtn.addEventListener("click", async () => {
    if (!CURRENT_CONV_ID) return;

    if (!recording) {
      if (!navigator.mediaDevices || !window.MediaRecorder) {
        alert("Voice notes aren't supported in this browser.");
        return;
      }
      try {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        mediaRecorder = new MediaRecorder(stream);
        chunks = [];
        mediaRecorder.ondataavailable = (e) => chunks.push(e.data);
        mediaRecorder.onstop = () => {
          const blob = new Blob(chunks, { type: "audio/webm" });
          if (blob.size > 6 * 1024 * 1024) {
            alert("Voice note too long.");
            return;
          }
          const reader = new FileReader();
          reader.onload = () => {
            const tempId = genTempId();
            renderMessage({
              id: null, conversation_id: CURRENT_CONV_ID, sender: ROLE,
              type: "voice", content: reader.result, file_name: null,
              status: "sent", time: new Date().toISOString(),
            }, tempId);
            socket.emit("send_message", {
              conversation_id: CURRENT_CONV_ID, type: "voice", audio: reader.result, temp_id: tempId,
            });
          };
          reader.readAsDataURL(blob);
          stream.getTracks().forEach((t) => t.stop());
        };
        mediaRecorder.start();
        recording = true;
        micBtn.classList.add("recording");
        micBtn.textContent = "⏹";
      } catch (err) {
        alert("Microphone access was denied.");
      }
    } else {
      mediaRecorder.stop();
      recording = false;
      micBtn.classList.remove("recording");
      micBtn.textContent = "🎤";
    }
  });
}

scrollToBottom();
