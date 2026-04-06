const DEFAULT_SETTINGS = {
  apiBase: "http://127.0.0.1:8000",
  frontendBase: "http://127.0.0.1:3000",
  runId: "",
};

const STORAGE_KEY = "sentinelOperatorExtensionSettings";

const state = {
  settings: { ...DEFAULT_SETTINGS },
  socket: null,
  socketState: "disconnected",
  snapshot: null,
  lastEventMessage: "Waiting for connection.",
  lastEventTime: null,
  connectPromise: null,
  requestCounter: 0,
};

const elements = {
  apiBaseInput: document.getElementById("api-base-input"),
  frontendBaseInput: document.getElementById("frontend-base-input"),
  runIdInput: document.getElementById("run-id-input"),
  noteInput: document.getElementById("note-input"),
  connectionPill: document.getElementById("connection-pill"),
  statusText: document.getElementById("run-status-text"),
  statusValue: document.getElementById("status-value"),
  recoveryValue: document.getElementById("recovery-value"),
  sessionValue: document.getElementById("session-value"),
  stepValue: document.getElementById("step-value"),
  goalValue: document.getElementById("goal-value"),
  stepLabelValue: document.getElementById("step-label-value"),
  handoffReasonValue: document.getElementById("handoff-reason-value"),
  operatorNoteValue: document.getElementById("operator-note-value"),
  lastEventMessage: document.getElementById("last-event-message"),
  lastEventTime: document.getElementById("last-event-time"),
  saveConnectButton: document.getElementById("save-connect-button"),
  openConsoleButton: document.getElementById("open-console-button"),
  resyncButton: document.getElementById("resync-button"),
  takeControlButton: document.getElementById("take-control-button"),
  returnButton: document.getElementById("return-button"),
  sendNoteButton: document.getElementById("send-note-button"),
};

function normalizeBaseUrl(value, fallback) {
  const trimmed = String(value || "").trim();
  if (!trimmed) {
    return fallback;
  }

  return trimmed.replace(/\/+$/, "");
}

function toWebSocketUrl(apiBase, runId) {
  const normalized = normalizeBaseUrl(apiBase, DEFAULT_SETTINGS.apiBase);
  const encodedRunId = encodeURIComponent(runId.trim());

  if (!encodedRunId) {
    throw new Error("Run ID is required.");
  }

  let socketBase = normalized;
  if (socketBase.startsWith("https://")) {
    socketBase = `wss://${socketBase.slice("https://".length)}`;
  } else if (socketBase.startsWith("http://")) {
    socketBase = `ws://${socketBase.slice("http://".length)}`;
  } else if (!socketBase.startsWith("ws://") && !socketBase.startsWith("wss://")) {
    socketBase = `ws://${socketBase}`;
  }

  return `${socketBase}/ws/${encodedRunId}`;
}

function formatEventTime(timestamp) {
  if (!timestamp) {
    return "-";
  }

  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) {
    return timestamp;
  }

  return date.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function setLastEvent(message, timestamp = new Date().toISOString()) {
  state.lastEventMessage = message;
  state.lastEventTime = timestamp;
  render();
}

function nextRequestId() {
  state.requestCounter += 1;
  return `ext-${Date.now()}-${state.requestCounter}`;
}

function readSettingsFromForm() {
  return {
    apiBase: normalizeBaseUrl(elements.apiBaseInput.value, DEFAULT_SETTINGS.apiBase),
    frontendBase: normalizeBaseUrl(elements.frontendBaseInput.value, DEFAULT_SETTINGS.frontendBase),
    runId: String(elements.runIdInput.value || "").trim(),
  };
}

async function persistSettings(settings) {
  state.settings = { ...settings };
  await chrome.storage.local.set({ [STORAGE_KEY]: state.settings });
}

async function loadSettings() {
  const stored = await chrome.storage.local.get(STORAGE_KEY);
  const saved = stored[STORAGE_KEY];
  if (!saved || typeof saved !== "object") {
    state.settings = { ...DEFAULT_SETTINGS };
    return;
  }

  state.settings = {
    apiBase: normalizeBaseUrl(saved.apiBase, DEFAULT_SETTINGS.apiBase),
    frontendBase: normalizeBaseUrl(saved.frontendBase, DEFAULT_SETTINGS.frontendBase),
    runId: String(saved.runId || "").trim(),
  };
}

function updateConnectionPill() {
  const pill = elements.connectionPill;
  pill.classList.remove("pill-connected", "pill-connecting", "pill-disconnected");

  if (state.socketState === "connected") {
    pill.textContent = "Connected";
    pill.classList.add("pill-connected");
    return;
  }

  if (state.socketState === "connecting") {
    pill.textContent = "Connecting";
    pill.classList.add("pill-connecting");
    return;
  }

  pill.textContent = "Disconnected";
  pill.classList.add("pill-disconnected");
}

function setTextContent(node, value) {
  node.textContent = value && String(value).trim() ? String(value) : "-";
}

function renderSnapshot() {
  const snapshot = state.snapshot;
  if (!snapshot) {
    elements.statusText.textContent = "No snapshot yet";
    setTextContent(elements.statusValue, "-");
    setTextContent(elements.recoveryValue, "-");
    setTextContent(elements.sessionValue, "-");
    setTextContent(elements.stepValue, "-");
    setTextContent(elements.goalValue, "-");
    setTextContent(elements.stepLabelValue, "-");
    setTextContent(elements.handoffReasonValue, "-");
    setTextContent(elements.operatorNoteValue, "-");
    return;
  }

  elements.statusText.textContent = `${snapshot.status} / ${snapshot.recovery_state}`;
  setTextContent(elements.statusValue, snapshot.status);
  setTextContent(elements.recoveryValue, snapshot.recovery_state);
  setTextContent(elements.sessionValue, snapshot.session_state);
  setTextContent(elements.stepValue, `${snapshot.current_step}/${snapshot.total_steps}`);
  setTextContent(elements.goalValue, snapshot.goal);
  setTextContent(elements.stepLabelValue, snapshot.current_step_label);
  setTextContent(elements.handoffReasonValue, snapshot.operator_handoff_reason);
  setTextContent(elements.operatorNoteValue, snapshot.operator_note);
}

function renderButtons() {
  const hasRun = Boolean(state.settings.runId);
  const connected = state.socketState === "connected";

  elements.resyncButton.disabled = !connected;
  elements.openConsoleButton.disabled = !hasRun;
  elements.takeControlButton.disabled = !hasRun;
  elements.returnButton.disabled = !hasRun;
  elements.sendNoteButton.disabled = !hasRun;
}

function render() {
  elements.apiBaseInput.value = state.settings.apiBase;
  elements.frontendBaseInput.value = state.settings.frontendBase;
  elements.runIdInput.value = state.settings.runId;
  updateConnectionPill();
  renderSnapshot();
  renderButtons();
  elements.lastEventMessage.textContent = state.lastEventMessage;
  elements.lastEventTime.textContent = formatEventTime(state.lastEventTime);
}

function closeSocket() {
  if (state.socket) {
    state.socket.onopen = null;
    state.socket.onmessage = null;
    state.socket.onerror = null;
    state.socket.onclose = null;
    state.socket.close();
    state.socket = null;
  }

  state.socketState = "disconnected";
  state.connectPromise = null;
  render();
}

async function ensureSocketConnected() {
  if (state.socket && state.socket.readyState === WebSocket.OPEN) {
    return state.socket;
  }

  if (state.connectPromise) {
    return state.connectPromise;
  }

  const runId = state.settings.runId.trim();
  if (!runId) {
    throw new Error("Run ID is required before connecting.");
  }

  state.socketState = "connecting";
  render();

  state.connectPromise = new Promise((resolve, reject) => {
    let socket;
    let settled = false;
    let opened = false;

    const fail = (message) => {
      if (settled) {
        return;
      }

      settled = true;
      state.socket = null;
      state.socketState = "disconnected";
      render();
      reject(new Error(message));
    };

    try {
      socket = new WebSocket(toWebSocketUrl(state.settings.apiBase, runId));
    } catch (error) {
      state.socketState = "disconnected";
      render();
      reject(error);
      return;
    }

    state.socket = socket;

    socket.onopen = () => {
      if (settled) {
        return;
      }

      opened = true;
      settled = true;
      state.socketState = "connected";
      setLastEvent(`Connected to run ${runId}.`);
      render();
      socket.send(JSON.stringify({ type: "resync" }));
      resolve(socket);
    };

    socket.onmessage = (event) => {
      try {
        const payload = JSON.parse(event.data);

        if (payload.type === "snapshot" && payload.payload) {
          state.snapshot = payload.payload;
          const summary = payload.payload.operator_handoff_reason
            ? `Snapshot updated. Handoff reason: ${payload.payload.operator_handoff_reason}`
            : `Snapshot updated. Run is ${payload.payload.status}.`;
          setLastEvent(summary, payload.payload.updated_at || new Date().toISOString());
          return;
        }

        if (payload.type === "intervention_ack") {
          setLastEvent(payload.message || "Intervention acknowledged.", payload.issued_at || new Date().toISOString());
          return;
        }

        if (payload.type === "pong") {
          setLastEvent("Connection heartbeat received.", payload.timestamp || new Date().toISOString());
        }
      } catch (error) {
        setLastEvent(`Received an unreadable socket payload: ${String(error)}`);
      }
    };

    socket.onerror = () => {
      const message = "Socket error. Check the backend URL and run ID.";
      setLastEvent(message);
      fail(message);
    };

    socket.onclose = () => {
      state.socket = null;
      state.socketState = "disconnected";
      render();

      if (!opened) {
        fail("Connection closed before the socket became ready.");
        return;
      }

      setLastEvent("Socket disconnected.");
    };
  }).finally(() => {
    state.connectPromise = null;
  });

  return state.connectPromise;
}

async function sendSocketMessage(payload) {
  const socket = await ensureSocketConnected();
  socket.send(JSON.stringify(payload));
}

async function connectFromForm() {
  const settings = readSettingsFromForm();
  await persistSettings(settings);
  closeSocket();

  if (!settings.runId) {
    state.snapshot = null;
    setLastEvent("Saved settings. Enter a run ID to connect.");
    render();
    return;
  }

  await ensureSocketConnected();
}

async function sendOperatorAction(action, note) {
  const payload = {
    type: "intervention",
    request_id: nextRequestId(),
    lease_id: state.snapshot?.lease_id || undefined,
    sequence_number:
      typeof state.snapshot?.sequence_number === "number" ? state.snapshot.sequence_number : undefined,
    action,
  };

  const trimmedNote = String(note || "").trim();
  if (trimmedNote) {
    payload.data = { note: trimmedNote };
  }

  await sendSocketMessage(payload);
}

async function sendOperatorNote(note) {
  const trimmedNote = String(note || "").trim();
  if (!trimmedNote) {
    throw new Error("Enter a note before sending.");
  }

  await sendSocketMessage({
    type: "intervention",
    request_id: nextRequestId(),
    lease_id: state.snapshot?.lease_id || undefined,
    sequence_number:
      typeof state.snapshot?.sequence_number === "number" ? state.snapshot.sequence_number : undefined,
    action: "note",
    data: { note: trimmedNote },
  });
}

async function openRunConsole() {
  const runId = state.settings.runId.trim();
  if (!runId) {
    throw new Error("Run ID is required before opening the run console.");
  }

  const frontendBase = normalizeBaseUrl(state.settings.frontendBase, DEFAULT_SETTINGS.frontendBase);
  await chrome.tabs.create({ url: `${frontendBase}/run/${encodeURIComponent(runId)}` });
}

async function handleAction(action) {
  try {
    const note = elements.noteInput.value;
    if (action === "note") {
      await sendOperatorNote(note);
    } else {
      await sendOperatorAction(action, note);
    }

    if (note.trim()) {
      elements.noteInput.value = "";
    }
  } catch (error) {
    setLastEvent(String(error instanceof Error ? error.message : error));
  }
}

async function handleResync() {
  try {
    await sendSocketMessage({ type: "resync" });
  } catch (error) {
    setLastEvent(String(error instanceof Error ? error.message : error));
  }
}

function bindEvents() {
  elements.saveConnectButton.addEventListener("click", async () => {
    try {
      await connectFromForm();
    } catch (error) {
      setLastEvent(String(error instanceof Error ? error.message : error));
    }
  });

  elements.openConsoleButton.addEventListener("click", async () => {
    try {
      await persistSettings(readSettingsFromForm());
      await openRunConsole();
    } catch (error) {
      setLastEvent(String(error instanceof Error ? error.message : error));
    }
  });

  elements.resyncButton.addEventListener("click", handleResync);
  elements.takeControlButton.addEventListener("click", () => handleAction("operator_takeover"));
  elements.returnButton.addEventListener("click", () => handleAction("return_to_agent"));
  elements.sendNoteButton.addEventListener("click", () => handleAction("note"));
}

async function initialize() {
  await loadSettings();
  render();
  bindEvents();

  if (!state.settings.runId) {
    setLastEvent("Enter a run ID and connect to a Sentinel run.");
    return;
  }

  try {
    await ensureSocketConnected();
  } catch (error) {
    setLastEvent(String(error instanceof Error ? error.message : error));
  }
}

window.addEventListener("beforeunload", () => {
  closeSocket();
});

initialize().catch((error) => {
  setLastEvent(String(error instanceof Error ? error.message : error));
});
