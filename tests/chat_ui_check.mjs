import {
  applyDecisionResponse,
  applyResolved,
  approvalLabel,
  buttonsEnabled,
  cardFromRequired,
  decisionBody,
  finishSse,
  foldEvents,
  maxSeq,
  parseSseChunk,
  runningTurnId,
  threadView,
} from "../src/milyonus/web/static/chat.mjs";

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

const required = {
  type: "approval.required",
  turn_id: "t_0123456789ab",
  seq: 4,
  approval_id: "a_0123456789ab",
  call_id: "toolu_1",
  name: "run_shell",
  args: { command: "ls" },
  risk: "danger",
  reason: "danger-class tool",
  findings: [{ signal: "pipe_to_shell", severity: "warn", detail: "piped" }],
  irreversible: false,
  expires_at: 1700000300,
};

const card = cardFromRequired(required);
assert(approvalLabel(card, 1700000000) === "Pending", approvalLabel(card, 1700000000));
assert(
  approvalLabel(card, 1700000300).includes("Waiting for the server to record the denial"),
  approvalLabel(card, 1700000300),
);
assert(card.decision === null, "pending card invented a decision");
assert(buttonsEnabled(card).allow === true, "allow");
assert(buttonsEnabled(card).allow_session === true, "allow_session");

const timed = applyResolved(card, {
  approval_id: card.approval_id,
  decision: "deny",
  by: "timeout",
});
assert(approvalLabel(timed) === "Denied (timeout)", approvalLabel(timed));
assert(timed.decision === "deny" && timed.by === "timeout", "timeout fields");
assert(buttonsEnabled(timed).allow === false, "timeout still clickable");

const restarted = applyResolved(card, { decision: "deny", by: "restart" });
assert(approvalLabel(restarted) === "Denied (restart)", approvalLabel(restarted));

const refused = applyDecisionResponse(card, 409, {
  error: "irreversible",
  message: "session grant refused",
});
assert(refused.status === "pending", "irreversible consumed the card");
assert(refused.decision === null, "irreversible stored a decision");
assert(approvalLabel(refused).includes("Session grant refused"), approvalLabel(refused));
assert(buttonsEnabled(refused).allow === true, "allow after refusal");
assert(buttonsEnabled(refused).deny === true, "deny after refusal");

const untouched = applyDecisionResponse(timed, 200, {
  approval_id: card.approval_id,
  decision: "allow",
  by: "user",
});
assert(untouched.decision === "deny" && untouched.by === "timeout", "200 overwrote timeout");
const stale = applyDecisionResponse(timed, 409, { error: "already_decided" });
assert(stale.decision === "deny" && stale.by === "timeout", "409 overwrote timeout");

const allowed = applyDecisionResponse(card, 200, {
  approval_id: card.approval_id,
  decision: "allow",
  by: "user",
});
assert(approvalLabel(allowed) === "Allowed (you)", approvalLabel(allowed));
const sessionGrant = applyDecisionResponse(card, 200, { decision: "allow_session", by: "user" });
assert(
  approvalLabel(sessionGrant) === "Allowed for this session (you)",
  approvalLabel(sessionGrant),
);

const late = applyDecisionResponse(card, 409, {
  error: "already_decided",
  message: "approval already decided",
});
assert(late.decision === null, "already_decided invented a decision");
assert(late.status === "pending", "already_decided closed the card");
assert(approvalLabel(late).includes("Already decided"), approvalLabel(late));

const missing = applyDecisionResponse(card, 404, { error: "not_found", message: "no such approval" });
assert(approvalLabel(missing) === "No such approval.", approvalLabel(missing));
assert(buttonsEnabled(missing).deny === false, "404 still clickable");

for (const decision of ["allow", "deny", "allow_session"]) {
  const body = decisionBody(decision);
  assert(JSON.stringify(body) === `{"decision":"${decision}"}`, JSON.stringify(body));
  assert(Object.keys(body).join() === "decision", "extra key");
}

let threw = false;
try {
  decisionBody("allow-forever");
} catch {
  threw = true;
}
assert(threw, "bad decision accepted");

const wire =
  'id: 1\nevent: turn.started\ndata: {"turn_id":"t_1","seq":1,"session_id":"s_1"}\n\n' +
  'id: 2\nevent: text.delta\ndata: {"turn_id":"t_1","seq":2,"text":"Hi"}\n\n' +
  'id: 3\nevent: text.delta\ndata: {"turn_id":"t_1","seq":3,"text":" there"}\n\n';
const splitAt = 24;
const head = parseSseChunk("", wire.slice(0, splitAt));
const tail = parseSseChunk(head.rest, wire.slice(splitAt));
const parsed = head.events.concat(tail.events);
assert(parsed.map((event) => event.text).filter(Boolean).join("") === "Hi there", JSON.stringify(parsed));
assert(tail.rest === "", `rest ${JSON.stringify(tail.rest)}`);

const finished = finishSse(
  'id: 4\nevent: text.delta\ndata: {"turn_id":"t_1","seq":4,"text":"!"}\n\n',
);
assert(finished[0].text === "!", "finish");

const events = [
  { type: "turn.started", turn_id: "t_1", seq: 1, session_id: "s_1" },
  { type: "text.delta", turn_id: "t_1", seq: 2, text: "Looking" },
  { type: "memory.proposed", turn_id: "t_1", seq: 3, text: "ignore me" },
  {
    type: "tool.call",
    turn_id: "t_1",
    seq: 4,
    call_id: "toolu_1",
    name: "run_shell",
    args_preview: '{"command": "ls"}',
    risk: "danger",
  },
  required,
  {
    type: "approval.resolved",
    turn_id: "t_1",
    seq: 5,
    approval_id: "a_0123456789ab",
    decision: "deny",
    by: "timeout",
  },
  {
    type: "text.delta",
    turn_id: "t_1",
    seq: 2,
    text: "Looking",
  },
  {
    type: "turn.completed",
    turn_id: "t_1",
    seq: 6,
    stop_reason: "end_turn",
    message_id: "m_asst",
  },
];
const view = threadView(
  [
    { id: "m_user", role: "user", turn: 0, content: "hello" },
    { id: "m_asst", role: "assistant", turn: 1, content: "Looking" },
  ],
  events,
);
assert(view[0].content === "hello", "user");
const assistant = view.find((item) => item.kind === "assistant");
assert(assistant.text === undefined, "flat text");
assert(
  assistant.parts.filter((part) => part.kind === "text").map((part) => part.text).join("") === "Looking",
  JSON.stringify(assistant.parts),
);
const shown = assistant.parts.find((part) => part.kind === "approval").card;
assert(approvalLabel(shown) === "Denied (timeout)", approvalLabel(shown));
assert(!JSON.stringify(assistant.parts).includes("ignore me"), "unknown event rendered");
assert(runningTurnId(events) === null, "completed turn still running");
assert(maxSeq(events) === 6, String(maxSeq(events)));

const open = [
  { type: "turn.started", turn_id: "t_9", seq: 1 },
  { type: "approval.required", turn_id: "t_9", seq: 2, ...required, seq: 2 },
];
assert(runningTurnId(open) === "t_9", runningTurnId(open));
const irreversible = cardFromRequired({ ...required, irreversible: true });
assert(irreversible.irreversible === true, "flag");
assert(buttonsEnabled(irreversible).allow_session === true, "button hidden before the server answers");

const storedOnly = threadView(
  [{ id: "m_user", role: "user", content: "hello" }],
  [
    { type: "turn.started", turn_id: "t_2", seq: 1 },
    {
      type: "turn.completed",
      turn_id: "t_2",
      seq: 2,
      stop_reason: "end_turn",
      message_id: "m_asst",
    },
  ],
);
const fromStore = storedOnly.find((item) => item.kind === "assistant");
assert(
  fromStore.parts.some((part) => part.kind === "text" && part.text === "stored answer") === false,
  "invented stored text",
);
const withStore = threadView(
  [
    { id: "m_user", role: "user", content: "hello" },
    { id: "m_asst", role: "assistant", content: "stored answer" },
  ],
  [
    { type: "turn.started", turn_id: "t_2", seq: 1 },
    {
      type: "turn.completed",
      turn_id: "t_2",
      seq: 2,
      stop_reason: "cancelled",
      message_id: "m_asst",
    },
  ],
);
const cancelled = withStore.find((item) => item.kind === "assistant");
assert(cancelled.stop_reason === "cancelled", cancelled.stop_reason);
assert(
  cancelled.parts.some((part) => part.text === "stored answer"),
  JSON.stringify(cancelled.parts),
);
assert(withStore.filter((item) => item.kind === "assistant").length === 1, "duplicate assistant");

console.log("ok");
