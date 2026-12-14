// Served as GET /chat.js. Talks only to the local session and approval routes.
// Model text is assigned with textContent.

const TOKEN_KEY = "milyonus.web.token";
const KNOWN = new Set([
  "text.delta",
  "tool.call",
  "tool.result",
  "approval.required",
  "approval.resolved",
  "usage",
  "turn.completed",
  "error",
]);

export const DECISION_BUTTONS = [
  ["allow", "Allow"],
  ["deny", "Deny"],
  ["allow_session", "Allow for this session"],
];

const DECISION_TEXT = {
  allow: "Allowed",
  deny: "Denied",
  allow_session: "Allowed for this session",
};

const BY_TEXT = {
  user: "you",
  timeout: "timeout",
  restart: "restart",
};

export function decisionBody(decision) {
  if (decision !== "allow" && decision !== "deny" && decision !== "allow_session") {
    throw new Error("invalid decision");
  }
  return { decision };
}

export function cardFromRequired(event) {
  const findings = Array.isArray(event.findings) ? event.findings : [];
  return {
    approval_id: event.approval_id,
    call_id: event.call_id,
    name: event.name,
    args: event.args,
    risk: event.risk,
    reason: event.reason,
    findings: findings.map((item) => ({ ...item })),
    irreversible: event.irreversible === true,
    expires_at: typeof event.expires_at === "number" ? event.expires_at : null,
    status: "pending",
    decision: null,
    by: null,
    note: null,
  };
}

export function applyResolved(card, event) {
  return {
    ...card,
    findings: card.findings.map((item) => ({ ...item })),
    status: "decided",
    decision: event.decision,
    by: event.by,
    note: null,
  };
}

export function applyDecisionResponse(card, status, body) {
  if (card.status === "decided") return card;
  const error = body && typeof body.error === "string" ? body.error : "";
  if (status === 200 && body && typeof body.decision === "string") {
    return {
      ...card,
      status: "decided",
      decision: body.decision,
      by: typeof body.by === "string" ? body.by : "user",
      note: null,
    };
  }
  if (status === 409 && error === "irreversible") {
    return { ...card, status: "pending", decision: null, by: null, note: "session grant refused" };
  }
  if (status === 409 && error === "already_decided") {
    return { ...card, status: "pending", decision: null, by: null, note: "already decided" };
  }
  if (status === 404) {
    return { ...card, status: "pending", decision: null, by: null, note: "no such approval" };
  }
  return { ...card, note: "decision was not accepted" };
}

export function approvalLabel(card, nowSeconds) {
  if (card.status === "decided") {
    const decision = DECISION_TEXT[card.decision] ?? String(card.decision);
    const by = BY_TEXT[card.by] ?? String(card.by);
    return `${decision} (${by})`;
  }
  if (card.note === "session grant refused") {
    return "Pending. Session grant refused. Allow once or deny.";
  }
  if (card.note === "already decided") {
    return "Already decided. Waiting for the recorded decision.";
  }
  if (card.note === "no such approval") return "No such approval.";
  if (card.note === "decision was not accepted") return "Pending. The decision was not accepted.";
  if (
    typeof nowSeconds === "number" &&
    typeof card.expires_at === "number" &&
    nowSeconds >= card.expires_at
  ) {
    return "Pending. Deadline passed. Waiting for the server to record the denial.";
  }
  return "Pending";
}

export function buttonsEnabled(card) {
  if (card.status === "decided" || card.note === "no such approval") {
    return { allow: false, deny: false, allow_session: false };
  }
  return { allow: true, deny: true, allow_session: true };
}

function parseFrame(frame) {
  let eventName = "";
  const dataLines = [];
  for (const rawLine of frame.split("\n")) {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (line === "" || line.startsWith(":")) continue;
    if (line.startsWith("event:")) eventName = line.slice(6).trim();
    else if (line.startsWith("data:")) dataLines.push(line.slice(5).replace(/^ /, ""));
  }
  if (dataLines.length === 0) return null;
  let payload;
  try {
    payload = JSON.parse(dataLines.join("\n"));
  } catch {
    return null;
  }
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) return null;
  return { ...payload, type: eventName };
}

export function parseSseChunk(buffer, chunk) {
  const frames = `${buffer}${chunk}`.split("\n\n");
  const rest = frames.pop() ?? "";
  const events = [];
  for (const frame of frames) {
    const event = parseFrame(frame);
    if (event) events.push(event);
  }
  return { events, rest };
}

export function finishSse(buffer) {
  const parsed = parseSseChunk("", buffer);
  if (parsed.rest.trim()) {
    const last = parseFrame(parsed.rest);
    if (last) parsed.events.push(last);
  }
  return parsed.events;
}

function textOf(parts) {
  return parts
    .filter((part) => part.kind === "text")
    .map((part) => part.text)
    .join("");
}

function applyToTurn(turn, event) {
  if (!KNOWN.has(event.type)) return;
  if (event.type === "text.delta") {
    const last = turn.parts[turn.parts.length - 1];
    const piece = typeof event.text === "string" ? event.text : "";
    if (last && last.kind === "text") last.text += piece;
    else turn.parts.push({ kind: "text", text: piece });
    return;
  }
  if (event.type === "tool.call") {
    turn.parts.push({
      kind: "tool",
      call_id: event.call_id,
      name: event.name,
      args_preview: event.args_preview,
      risk: event.risk,
      result: null,
      blocked: null,
    });
    return;
  }
  if (event.type === "tool.result") {
    const tool = [...turn.parts]
      .reverse()
      .find((part) => part.kind === "tool" && part.call_id === event.call_id);
    const result = {
      ok: event.ok === true,
      preview: event.preview,
      duration_ms: event.duration_ms,
      truncated: event.truncated === true,
    };
    if (tool) tool.result = result;
    else {
      turn.parts.push({
        kind: "tool",
        call_id: event.call_id,
        name: "",
        args_preview: "",
        risk: "",
        result,
        blocked: null,
      });
    }
    return;
  }
  if (event.type === "approval.required") {
    turn.parts.push({ kind: "approval", card: cardFromRequired(event) });
    return;
  }
  if (event.type === "approval.resolved") {
    const part = turn.parts.find(
      (item) => item.kind === "approval" && item.card.approval_id === event.approval_id,
    );
    if (part) part.card = applyResolved(part.card, event);
    else turn.parts.push({ kind: "approval", card: applyResolved(cardFromRequired({
      approval_id: event.approval_id,
      call_id: event.call_id,
      name: "",
      args: null,
      risk: "",
      reason: "",
      findings: [],
      irreversible: false,
      expires_at: null,
    }), event) });
    return;
  }
  if (event.type === "usage") {
    turn.parts.push({
      kind: "usage",
      input_tokens: event.input_tokens,
      output_tokens: event.output_tokens,
      cost_usd: event.cost_usd,
      cost_estimated: event.cost_estimated === true,
      pressure: event.pressure,
    });
    return;
  }
  if (event.type === "error") {
    const tool = [...turn.parts]
      .reverse()
      .find((part) => part.kind === "tool" && part.call_id === event.call_id);
    if (event.code === "tool_blocked" && tool) {
      tool.blocked = typeof event.message === "string" ? event.message : "";
      return;
    }
    turn.parts.push({
      kind: "error",
      code: event.code,
      message: typeof event.message === "string" ? event.message : "",
      call_id: event.call_id ?? null,
    });
    return;
  }
  if (event.type === "turn.completed") {
    turn.stop_reason = event.stop_reason ?? null;
    turn.message_id = event.message_id ?? null;
  }
}

export function foldEvents(events) {
  const seen = new Set();
  const ordered = [];
  for (const event of events || []) {
    if (!event || typeof event.seq !== "number" || seen.has(event.seq)) continue;
    seen.add(event.seq);
    ordered.push(event);
  }
  ordered.sort((left, right) => left.seq - right.seq);
  const turns = [];
  const byId = new Map();
  for (const event of ordered) {
    if (event.type === "turn.started") {
      const turn = {
        turn_id: event.turn_id,
        parts: [],
        stop_reason: null,
        message_id: null,
      };
      turns.push(turn);
      byId.set(event.turn_id, turn);
      continue;
    }
    const turn = byId.get(event.turn_id);
    if (turn) applyToTurn(turn, event);
  }
  return turns;
}

export function runningTurnId(events) {
  const turns = foldEvents(events);
  for (let index = turns.length - 1; index >= 0; index -= 1) {
    if (turns[index].stop_reason == null) return turns[index].turn_id;
  }
  return null;
}

export function maxSeq(events) {
  let max = 0;
  for (const event of events || []) {
    if (event && typeof event.seq === "number" && event.seq > max) max = event.seq;
  }
  return max;
}

function userItem(row) {
  return { kind: "user", id: row.id, content: String(row.content ?? "") };
}

function plainAssistant(row) {
  return {
    kind: "assistant",
    turn_id: null,
    parts: [{ kind: "text", text: String(row.content ?? "") }],
    stop_reason: null,
    message_id: row.id ?? null,
  };
}

function otherItem(row) {
  return {
    kind: "other",
    id: row.id,
    role: String(row.role ?? ""),
    content: String(row.content ?? ""),
  };
}

function partsForTurn(turn, assistants) {
  const stored = turn.message_id ? assistants.get(turn.message_id) : undefined;
  if (!textOf(turn.parts) && stored && stored.content) {
    return [{ kind: "text", text: String(stored.content) }, ...turn.parts.filter((part) => part.kind !== "text")];
  }
  return turn.parts;
}

export function threadView(messages, events) {
  const rows = Array.isArray(messages) ? messages : [];
  const turns = foldEvents(events);
  if (turns.length === 0) {
    return rows.map((row) => {
      if (row.role === "user") return userItem(row);
      if (row.role === "assistant") return plainAssistant(row);
      return otherItem(row);
    });
  }
  const assistants = new Map(
    rows.filter((row) => row.role === "assistant" && row.id).map((row) => [row.id, row]),
  );
  const items = [];
  const consumed = new Set();
  let turnIndex = 0;
  for (const row of rows) {
    if (row.role === "user") {
      items.push(userItem(row));
      const turn = turns[turnIndex];
      if (turn) {
        if (turn.message_id) consumed.add(turn.message_id);
        items.push({
          kind: "assistant",
          turn_id: turn.turn_id,
          parts: partsForTurn(turn, assistants),
          stop_reason: turn.stop_reason,
          message_id: turn.message_id,
        });
        turnIndex += 1;
      }
    } else if (row.role === "assistant") {
      if (!row.id || !consumed.has(row.id)) items.push(plainAssistant(row));
    } else {
      items.push(otherItem(row));
    }
  }
  while (turnIndex < turns.length) {
    const turn = turns[turnIndex];
    items.push({
      kind: "assistant",
      turn_id: turn.turn_id,
      parts: partsForTurn(turn, assistants),
      stop_reason: turn.stop_reason,
      message_id: turn.message_id,
    });
    turnIndex += 1;
  }
  return items;
}

const state = {
  token: "",
  sessions: [],
  sessionId: null,
  sessionTitle: null,
  messages: [],
  events: [],
  notes: new Map(),
  deciding: new Set(),
  stream: null,
  reading: false,
  sending: false,
  cancelling: false,
  error: "",
  composerNote: "",
};

function $(id) {
  return document.getElementById(id);
}

function overlay(card) {
  if (card.status === "decided") return card;
  const note = state.notes.get(card.approval_id);
  if (!note) return card;
  return applyDecisionResponse(card, note.status, note.body);
}

function nowSeconds() {
  return Date.now() / 1000;
}

function formatWhen(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds)) return "unknown";
  return new Date(seconds * 1000).toLocaleString();
}

function field(parent, label, value) {
  const line = document.createElement("p");
  const name = document.createElement("span");
  name.textContent = `${label}: `;
  const text = document.createElement("span");
  text.textContent = value == null ? "" : String(value);
  line.append(name, text);
  parent.append(line);
}

function renderApproval(card) {
  const shown = overlay(card);
  const article = document.createElement("article");
  article.className = "approval";
  if (shown.irreversible) article.classList.add("irreversible");
  if (shown.status === "decided" && shown.decision) article.classList.add("decided", shown.decision);
  const title = document.createElement("h2");
  title.textContent = "Approval";
  article.append(title);
  const status = document.createElement("p");
  status.className = "approval-status";
  status.textContent = approvalLabel(shown, nowSeconds());
  article.append(status);
  field(article, "Tool", shown.name);
  field(article, "Risk", shown.risk);
  field(article, "Reason", shown.reason);
  field(article, "Irreversible", shown.irreversible ? "yes" : "no");
  field(article, "Expires", formatWhen(shown.expires_at));
  field(article, "Id", shown.approval_id);
  const argsLabel = document.createElement("p");
  argsLabel.textContent = "Arguments (redacted)";
  const args = document.createElement("pre");
  args.textContent =
    shown.args == null ? "" : typeof shown.args === "string" ? shown.args : JSON.stringify(shown.args, null, 2);
  article.append(argsLabel, args);
  const findingsLabel = document.createElement("p");
  findingsLabel.textContent = "Findings";
  article.append(findingsLabel);
  if (!shown.findings.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "No findings.";
    article.append(empty);
  } else {
    const list = document.createElement("ul");
    list.className = "findings";
    for (const finding of shown.findings) {
      const item = document.createElement("li");
      item.textContent = `${finding.severity}: ${finding.signal} — ${finding.detail}`;
      list.append(item);
    }
    article.append(list);
  }
  const enabled = buttonsEnabled(shown);
  const actions = document.createElement("div");
  actions.className = "approval-actions";
  for (const [decision, label] of DECISION_BUTTONS) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.decision = decision;
    button.dataset.approval = shown.approval_id;
    button.textContent = label;
    button.disabled = !enabled[decision] || state.deciding.has(shown.approval_id);
    actions.append(button);
  }
  article.append(actions);
  if (enabled.allow_session) {
    const hint = document.createElement("p");
    hint.className = "muted";
    hint.textContent = shown.irreversible
      ? "This call is irreversible. Allow for this session stays pending if the server refuses the grant."
      : "Allow for this session grants this tool name in this chat until the server process exits.";
    article.append(hint);
  }
  return article;
}

function renderTool(part) {
  const block = document.createElement("div");
  block.className = "tool";
  const title = document.createElement("p");
  title.textContent = `Tool ${part.name || ""} (${part.risk || ""})`;
  const preview = document.createElement("pre");
  preview.textContent = part.args_preview || "";
  block.append(title, preview);
  if (part.blocked) {
    const blocked = document.createElement("p");
    blocked.textContent = `Blocked. ${part.blocked}`;
    block.append(blocked);
  } else if (part.result) {
    const result = document.createElement("p");
    const word = part.result.ok ? "Result" : "Error";
    result.textContent = `${word} (${part.result.duration_ms} ms)`;
    const body = document.createElement("pre");
    body.textContent = part.result.preview || "";
    block.append(result, body);
    if (part.result.truncated) {
      const note = document.createElement("p");
      note.className = "muted";
      note.textContent = "Preview truncated.";
      block.append(note);
    }
  }
  return block;
}

function renderPart(part) {
  if (part.kind === "text") {
    const paragraph = document.createElement("p");
    paragraph.className = "body";
    paragraph.textContent = part.text;
    return paragraph;
  }
  if (part.kind === "tool") return renderTool(part);
  if (part.kind === "approval") return renderApproval(part.card);
  if (part.kind === "error") {
    const paragraph = document.createElement("p");
    paragraph.className = "stop";
    paragraph.textContent = `${part.code}: ${part.message}`;
    return paragraph;
  }
  if (part.kind === "usage") {
    const paragraph = document.createElement("p");
    paragraph.className = "usage";
    const estimated = part.cost_estimated ? " estimated" : "";
    paragraph.textContent =
      `This completion: ${part.input_tokens} in, ${part.output_tokens} out` +
      ` (${part.cost_usd} USD${estimated}). Pressure ${part.pressure}.`;
    return paragraph;
  }
  return null;
}

function renderAssistant(item) {
  const block = document.createElement("div");
  block.className = "turn";
  const who = document.createElement("p");
  who.className = "role";
  who.textContent = "Milyonus";
  block.append(who);
  if (!item.parts.length && item.stop_reason == null) {
    const waiting = document.createElement("p");
    waiting.className = "muted";
    waiting.textContent = "Waiting for the stream.";
    block.append(waiting);
  }
  for (const part of item.parts) {
    const node = renderPart(part);
    if (node) block.append(node);
  }
  if (item.stop_reason === "cancelled") {
    const line = document.createElement("p");
    line.className = "stop";
    line.textContent = "This turn was cancelled.";
    block.append(line);
  } else if (item.stop_reason === "error") {
    const line = document.createElement("p");
    line.className = "stop";
    line.textContent = "This turn stopped on a provider error.";
    block.append(line);
  }
  return block;
}

function renderUser(item) {
  const block = document.createElement("div");
  block.className = "bubble user";
  const who = document.createElement("p");
  who.className = "role";
  who.textContent = "You";
  const body = document.createElement("p");
  body.className = "body";
  body.textContent = item.content;
  block.append(who, body);
  return block;
}

function renderOther(item) {
  const block = document.createElement("div");
  block.className = "bubble";
  const who = document.createElement("p");
  who.className = "role";
  who.textContent = item.role;
  const body = document.createElement("p");
  body.className = "body";
  body.textContent = item.content;
  block.append(who, body);
  return block;
}

function pendingCards(items) {
  const cards = [];
  for (const item of items) {
    if (item.kind !== "assistant") continue;
    for (const part of item.parts) {
      if (part.kind === "approval") cards.push(overlay(part.card));
    }
  }
  return cards;
}

function paint() {
  const thread = $("thread");
  const stick = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80;
  const top = thread.scrollTop;
  renderSessions();
  const items = threadView(state.messages, state.events);
  thread.replaceChildren();
  if (!state.sessionId) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "Choose a chat or start one.";
    thread.append(empty);
  } else if (!items.length) {
    const empty = document.createElement("p");
    empty.className = "muted";
    empty.textContent = "No messages yet.";
    thread.append(empty);
  } else {
    for (const item of items) {
      if (item.kind === "user") thread.append(renderUser(item));
      else if (item.kind === "assistant") thread.append(renderAssistant(item));
      else thread.append(renderOther(item));
    }
  }
  const title = $("session-title");
  title.textContent = state.sessionId ? state.sessionTitle || "Untitled" : "No chat selected";
  $("session-id").textContent = state.sessionId || "";
  $("banner").textContent = state.error;
  const running = runningTurnId(state.events);
  $("send").disabled = !state.sessionId || !state.token || state.sending || running !== null;
  const cancel = $("cancel");
  cancel.hidden = running === null;
  cancel.disabled = state.cancelling;
  $("composer-note").textContent = state.composerNote;
  const cards = pendingCards(items);
  const pending = cards.filter((card) => card.status !== "decided");
  const lastAssistant = [...items].reverse().find((item) => item.kind === "assistant");
  const live = $("live-status");
  let liveText = "";
  let liveMode = "polite";
  if (pending.length) {
    liveMode = "assertive";
    liveText = `Approval required for ${pending[0].name}. ${approvalLabel(pending[0], nowSeconds())}`;
  } else if (running) {
    liveText = "Assistant is responding.";
  } else if (cards.length && cards[cards.length - 1].status === "decided") {
    liveText = approvalLabel(cards[cards.length - 1], nowSeconds());
  } else if (lastAssistant && lastAssistant.stop_reason === "cancelled") {
    liveText = "This turn was cancelled.";
  } else if (lastAssistant && lastAssistant.stop_reason === "error") {
    liveText = "This turn stopped on a provider error.";
  }
  if (live.getAttribute("aria-live") !== liveMode) live.setAttribute("aria-live", liveMode);
  if (live.textContent !== liveText) live.textContent = liveText;
  if (stick) thread.scrollTop = thread.scrollHeight;
  else thread.scrollTop = top;
}

function renderSessions() {
  const list = $("sessions");
  list.replaceChildren();
  if (!state.token) {
    const item = document.createElement("li");
    item.className = "muted";
    item.textContent = "Save the bearer token to load chats.";
    list.append(item);
    return;
  }
  if (!state.sessions.length) {
    const item = document.createElement("li");
    item.className = "muted";
    item.textContent = "No web chats yet.";
    list.append(item);
    return;
  }
  for (const session of state.sessions) {
    const item = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "session";
    if (session.id === state.sessionId) button.setAttribute("aria-current", "true");
    const title = document.createElement("span");
    title.className = "session-title";
    title.textContent = session.title || "Untitled";
    const id = document.createElement("span");
    id.className = "session-id";
    id.textContent = session.id;
    button.append(title, id);
    button.addEventListener("click", () => {
      openSession(session.id);
    });
    item.append(button);
    list.append(item);
  }
}

async function readJson(response) {
  try {
    return await response.json();
  } catch {
    return null;
  }
}

function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  if (state.token) headers.set("Authorization", `Bearer ${state.token}`);
  if (options.body != null && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  return fetch(path, { ...options, headers });
}

async function refreshSessions() {
  if (!state.token) {
    state.sessions = [];
    paint();
    return;
  }
  const response = await api("/v1/sessions");
  if (response.status === 401) {
    state.error = "The bearer token was not accepted.";
    state.sessions = [];
    paint();
    return;
  }
  if (!response.ok) {
    state.error = "The session list failed.";
    paint();
    return;
  }
  const body = await readJson(response);
  state.sessions = body && Array.isArray(body.sessions) ? body.sessions : [];
  state.error = "";
  paint();
}

async function reloadMessages(id) {
  const response = await api(`/v1/sessions/${encodeURIComponent(id)}`);
  if (state.sessionId !== id) return;
  if (response.status === 404) {
    state.error = "No such session.";
    state.messages = [];
    return;
  }
  if (!response.ok) {
    state.error = "The thread did not load.";
    return;
  }
  const body = await readJson(response);
  if (state.sessionId !== id || !body) return;
  state.messages = Array.isArray(body.messages) ? body.messages : [];
  state.sessionTitle = body.title || null;
  state.error = "";
}

function stopStream() {
  if (state.stream) state.stream.abort();
  state.stream = null;
  state.reading = false;
}

function wait(ms, controller) {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, ms);
    controller.signal.addEventListener(
      "abort",
      () => {
        clearTimeout(timer);
        resolve();
      },
      { once: true },
    );
  });
}

function stale(controller, sessionId, bucket) {
  return controller.signal.aborted || state.sessionId !== sessionId || state.events !== bucket;
}

function takeEvents(bucket, events) {
  if (!events.length) return false;
  const completed = events.some((event) => event.type === "turn.completed");
  bucket.push(...events);
  paint();
  if (completed) {
    const sessionId = state.sessionId;
    reloadMessages(sessionId).then(() => {
      if (state.sessionId === sessionId && state.events === bucket) {
        state.cancelling = false;
        paint();
      }
    });
    refreshSessions();
  }
  return completed;
}

async function follow(controller, sessionId, bucket, attempt) {
  if (stale(controller, sessionId, bucket)) return;
  const from = maxSeq(bucket);
  let response;
  try {
    response = await api(`/v1/sessions/${encodeURIComponent(sessionId)}/stream?from=${from}`, {
      signal: controller.signal,
      headers: { Accept: "text/event-stream" },
    });
  } catch {
    if (stale(controller, sessionId, bucket)) return;
    if (runningTurnId(bucket) && attempt < 5) {
      await wait(Math.min(1000 * (attempt + 1), 5000), controller);
      if (stale(controller, sessionId, bucket)) return;
      await follow(controller, sessionId, bucket, attempt + 1);
      return;
    }
    state.error = "The stream stopped.";
    paint();
    if (state.stream === controller) state.reading = false;
    return;
  }
  if (stale(controller, sessionId, bucket)) return;
  if (!response.ok || !response.body) {
    state.error =
      response.status === 401 ? "The bearer token was not accepted." : "The stream did not open.";
    paint();
    if (state.stream === controller) state.reading = false;
    return;
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let pending = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (stale(controller, sessionId, bucket)) return;
      if (done) {
        takeEvents(bucket, finishSse(pending + decoder.decode()));
        break;
      }
      const parsed = parseSseChunk(pending, decoder.decode(value, { stream: true }));
      pending = parsed.rest;
      takeEvents(bucket, parsed.events);
    }
  } catch {
    if (stale(controller, sessionId, bucket)) return;
    if (runningTurnId(bucket) && attempt < 5) {
      await wait(Math.min(1000 * (attempt + 1), 5000), controller);
      if (stale(controller, sessionId, bucket)) return;
      await follow(controller, sessionId, bucket, attempt + 1);
      return;
    }
    state.error = "The stream stopped.";
    paint();
    if (state.stream === controller) state.reading = false;
    return;
  }
  if (stale(controller, sessionId, bucket)) return;
  if (runningTurnId(bucket)) {
    await wait(Math.min(1000 * (attempt + 1), 5000), controller);
    if (stale(controller, sessionId, bucket)) return;
    await follow(controller, sessionId, bucket, attempt + 1);
    return;
  }
  if (state.stream === controller) state.reading = false;
}

function startStream(sessionId) {
  stopStream();
  const controller = new AbortController();
  state.stream = controller;
  state.reading = true;
  follow(controller, sessionId, state.events, 0);
}

function ensureStream(sessionId) {
  if (state.reading && state.sessionId === sessionId && state.stream) return;
  startStream(sessionId);
}

async function openSession(id) {
  stopStream();
  state.sessionId = id;
  state.sessionTitle = null;
  state.messages = [];
  state.events = [];
  state.notes = new Map();
  state.deciding.clear();
  state.composerNote = "";
  state.error = "";
  state.cancelling = false;
  const known = state.sessions.find((session) => session.id === id);
  if (known) state.sessionTitle = known.title || null;
  paint();
  await reloadMessages(id);
  if (state.sessionId !== id) return;
  paint();
  startStream(id);
}

async function saveToken(raw) {
  const token = raw.trim();
  state.token = token;
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token);
    else sessionStorage.removeItem(TOKEN_KEY);
  } catch {
    state.error = "This tab could not store the token.";
  }
  await refreshSessions();
}

async function createSession(title) {
  const payload = title ? { title } : {};
  const response = await api("/v1/sessions", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  const body = await readJson(response);
  if (response.status === 401) {
    state.error = "The bearer token was not accepted.";
    paint();
    return;
  }
  if (response.status !== 201 || !body || typeof body.id !== "string") {
    state.error = (body && body.message) || "The chat was not created.";
    paint();
    return;
  }
  $("title").value = "";
  await refreshSessions();
  await openSession(body.id);
}

async function sendMessage(text) {
  const id = state.sessionId;
  if (!id) return;
  state.sending = true;
  state.composerNote = "";
  paint();
  let response;
  let body;
  try {
    response = await api(`/v1/sessions/${encodeURIComponent(id)}/messages`, {
      method: "POST",
      body: JSON.stringify({ text }),
    });
    body = await readJson(response);
  } catch {
    state.sending = false;
    state.composerNote = "The message was not sent.";
    paint();
    return;
  }
  state.sending = false;
  if (state.sessionId !== id) return;
  if (response.status === 202) {
    $("text").value = "";
    state.composerNote = "";
    await reloadMessages(id);
    ensureStream(id);
    paint();
    return;
  }
  if (response.status === 409 && body && body.error === "turn_active") {
    state.composerNote = "A turn is already running.";
    ensureStream(id);
    paint();
    return;
  }
  state.composerNote = (body && body.message) || "The message was not accepted.";
  paint();
}

async function cancelTurn() {
  const id = state.sessionId;
  const turnId = runningTurnId(state.events);
  if (!id || !turnId) return;
  state.cancelling = true;
  state.composerNote = "Cancelling.";
  paint();
  let response;
  let body;
  try {
    response = await api(`/v1/sessions/${encodeURIComponent(id)}/cancel`, {
      method: "POST",
      body: JSON.stringify({ turn_id: turnId }),
    });
    body = await readJson(response);
  } catch {
    state.cancelling = false;
    state.composerNote = "Cancel was not sent.";
    paint();
    return;
  }
  if (response.status === 202) {
    state.composerNote = "Cancelling.";
    paint();
    return;
  }
  state.cancelling = false;
  state.composerNote = (body && body.message) || "That turn is not running.";
  paint();
}

async function decide(approvalId, decision) {
  if (state.deciding.has(approvalId)) return;
  let payload;
  try {
    payload = decisionBody(decision);
  } catch {
    return;
  }
  state.deciding.add(approvalId);
  paint();
  try {
    const response = await api(`/v1/approvals/${encodeURIComponent(approvalId)}`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    const body = await readJson(response);
    state.notes.set(approvalId, { status: response.status, body });
    ensureStream(state.sessionId);
  } catch {
    state.notes.set(approvalId, { status: 0, body: null });
  } finally {
    state.deciding.delete(approvalId);
    paint();
  }
}

function boot() {
  try {
    state.token = sessionStorage.getItem(TOKEN_KEY) || "";
  } catch {
    state.token = "";
  }
  $("token").value = state.token;
  $("token-form").addEventListener("submit", (event) => {
    event.preventDefault();
    saveToken($("token").value);
  });
  $("clear-token").addEventListener("click", () => {
    $("token").value = "";
    stopStream();
    state.sessionId = null;
    state.messages = [];
    state.events = [];
    saveToken("");
  });
  $("toggle-token").addEventListener("click", () => {
    const input = $("token");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    $("toggle-token").textContent = show ? "Hide" : "Show";
  });
  $("new-session").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!state.token) {
      state.error = "Save the bearer token first.";
      paint();
      return;
    }
    createSession($("title").value.trim());
  });
  $("composer").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = $("text").value.trim();
    if (!text) {
      state.composerNote = "Enter a message.";
      paint();
      return;
    }
    sendMessage(text);
  });
  $("text").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey) {
      event.preventDefault();
      $("composer").requestSubmit();
    }
  });
  $("cancel").addEventListener("click", () => {
    cancelTurn();
  });
  $("thread").addEventListener("click", (event) => {
    const target = event.target instanceof Element ? event.target : event.target.parentElement;
    const button = target && target.closest("button[data-decision]");
    if (!button || button.disabled) return;
    decide(button.dataset.approval, button.dataset.decision);
  });
  setInterval(() => {
    if (document.hidden || !state.sessionId) return;
    const pending = pendingCards(threadView(state.messages, state.events)).some(
      (card) => card.status !== "decided",
    );
    if (pending) paint();
  }, 1000);
  paint();
  if (state.token) refreshSessions();
}

if (typeof document !== "undefined") boot();
