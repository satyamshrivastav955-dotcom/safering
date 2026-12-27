// What callers say is untrusted, so everything is written with textContent, never as HTML.
const $ = (id) => document.getElementById(id);
const AI_NAMES = {
  offline: "rules only, no AI",
  local: "free AI on this computer",
  claude: "Claude",
};
const VERDICTS = {
  unknown: "Checking",
  safe: "No warning signs",
  suspicious: "Suspicious",
  scam: "Scam",
};
const OUTCOMES = {
  scam_blocked: "Ended by SafeRing",
  connected: "Put through",
  message_taken: "Message taken",
  declined: "Declined",
  ended_by_owner: "Ended from here",
  caller_left: "Caller hung up",
  failed: "Connection failed",
};
const RESULTS = {
  connect: "Took the call",
  decline: "Ended the call",
  message: "Asked for a message",
  no_answer: "Didn't answer",
  over: "Told why the call ended",
};
const SUSPICIOUS_AT = 0.35;
const SCAM_AT = 0.6;

let state = null;
let selected = null;
let scenarios = [];
let playing = 0;
let drawn = { call: null, turns: 0, signals: 0 };

// Talking to the server

async function send(path, body = {}) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-SafeRing": "1" },
    body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) {
    throw new Error(typeof result.detail === "string" ? result.detail : "That didn't work.");
  }
  return result;
}

const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// One request is always waiting for the next change, so updates arrive as they happen.
let waiting = null;
let fresh = true;

function wake() {
  fresh = true;
  waiting?.abort();
}

async function follow() {
  for (;;) {
    const query = new URLSearchParams();
    if (selected) query.set("call", selected);
    if (state && !fresh) query.set("after", state.version);
    fresh = false;
    waiting = new AbortController();
    try {
      const response = await fetch(`/api/state?${query}`, {
        cache: "no-store",
        signal: waiting.signal,
      });
      if (!response.ok) throw new Error();
      take(await response.json());
      await pause(50);
    } catch (error) {
      if (error.name === "AbortError") continue;
      report(new Error("Lost the connection to SafeRing. Trying again."));
      lost = true;
      fresh = true;
      await pause(1500);
    }
  }
}

let lost = false;
function take(next) {
  if (lost) report(null);
  lost = false;
  const known = new Set(state?.calls.map((call) => call.id));
  const incoming = next.calls.find((call) => !call.outcome && !known.has(call.id));
  state = next;
  if (incoming && incoming.id !== selected) {
    selected = incoming.id;
    fresh = true;
  }
  draw();
}

function report(error) {
  $("problem").textContent = error ? error.message : "";
  $("problem").hidden = !error;
}

function run(action) {
  return async (event) => {
    event?.preventDefault();
    try {
      report(null);
      await action(event);
    } catch (error) {
      report(error);
    }
  };
}

// Building the page

function element(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function shape(tag, attributes, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

const icon = (name) => shape("svg", { class: "icon", "aria-hidden": "true" }, shape("use", { href: `#i-${name}` }));
const percent = (risk) => `${Math.round(risk * 100)}%`;
const clock = (iso) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
const verdictText = (call) =>
  call.outcome && call.verdict === "unknown" ? "Not enough to judge" : VERDICTS[call.verdict];
const person = (role) => state.people.find((item) => item.role === role)?.name;

function plural(count, one, many) {
  return `${count} ${count === 1 ? one : many}`;
}

function drawRail() {
  const demo = state.mode === "demo";
  const ai = AI_NAMES[state.brain] ?? AI_NAMES.offline;
  $("mode").textContent = demo ? `Demo on this computer, ${ai}` : "Answering your phone";
  $("available").checked = state.available;
  $("available-text").textContent = state.available
    ? `Rings ${state.people.map((item) => item.name).join(" or ")}`
    : "Takes messages only";
  $("demo").hidden = !demo;
  $("empty-play").hidden = !demo;
  const guardian = person("guardian");
  $("empty-text").textContent = guardian
    ? `Scam calls end before any phone rings. ${person("owner")} is rung for callers with no ` +
      `warning signs, and ${guardian} for suspicious ones. Whoever answers can question the ` +
      "caller through SafeRing while they wait on hold."
    : `Scam calls end before any phone rings. For other callers, ${person("owner")} is rung and ` +
      "can question them through SafeRing while they wait on hold.";

  const count = (outcome) => state.calls.filter((call) => call.outcome === outcome).length;
  $("tally").textContent = state.calls.length
    ? `${plural(count("scam_blocked"), "scam", "scams")} ended, ${count("connected")} put through, ` +
      `${plural(state.calls.length, "call", "calls")} in total`
    : "Calls appear here as they come in.";
  $("calls").replaceChildren(
    ...state.calls.map((call) => {
      const button = element(
        "button",
        `row ${call.verdict}`,
        icon(call.verdict),
        element("span", "", call.name ?? "Unknown caller"),
        element("time", "", clock(call.started_at)),
        element("span", "note", call.outcome ? OUTCOMES[call.outcome] : "On the line"),
      );
      button.setAttribute("aria-current", String(call.id === selected));
      button.setAttribute(
        "aria-label",
        `${call.name ?? "Unknown caller"}, ${verdictText(call)}, ` +
          `${call.outcome ? OUTCOMES[call.outcome] : "on the line"}`,
      );
      button.addEventListener("click", () => {
        selected = call.id;
        wake();
      });
      return element("li", "", button);
    }),
  );
}

/** Mark the words that set off each warning sign. */
function marked(text, signals) {
  const spans = signals
    .map((signal) => ({ signal, at: text.replaceAll("\u2019", "'").indexOf(signal.match) }))
    .filter((span) => span.at >= 0)
    .sort((a, b) => a.at - b.at || b.signal.match.length - a.signal.match.length);
  const parts = [];
  let from = 0;
  for (const { signal, at } of spans) {
    if (at < from) continue;
    parts.push(text.slice(from, at));
    from = at + signal.match.length;
    parts.push(element("mark", signal.hard ? "hard" : "", text.slice(at, from)));
  }
  return [...parts, text.slice(from)];
}

function turnNode(turn, call, isNew) {
  const kind = turn.speaker === "agent" ? "agent" : "human";
  const onPerson = turn.side === "person" ? " on-person" : "";
  const names = {
    agent: turn.relayed
      ? turn.side === "caller"
        ? "SafeRing passes on the question"
        : "SafeRing passes on the answer"
      : "SafeRing",
    caller: "Caller",
    person: call.consult?.name,
  };
  const pressed = turn.speaker === "person" && /^[0-9*#]$/.test(turn.text);
  const said = pressed
    ? [element("kbd", "", turn.text), "pressed"]
    : turn.speaker === "caller"
      ? marked(turn.text, call.signals)
      : [turn.text];
  return element(
    "li",
    `${kind}${onPerson}${turn.relayed ? " relayed" : ""}${isNew ? " new" : ""}`,
    element("span", "speaker", names[turn.speaker]),
    element("p", "", ...said),
  );
}

function drawTurns(call) {
  const list = $("turns");
  const atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
  list.querySelector(".speaking")?.remove();
  const same = drawn.call === call.id && drawn.signals === call.signals.length;
  if (same) {
    list.append(...call.turns.slice(drawn.turns).map((turn) => turnNode(turn, call, true)));
  } else {
    const old = drawn.call === call.id ? drawn.turns : call.turns.length;
    list.replaceChildren(...call.turns.map((turn, i) => turnNode(turn, call, i >= old)));
  }
  if (call.speaking) {
    const node = turnNode({ speaker: "agent", side: "caller", text: call.speaking }, call, false);
    node.classList.add("speaking");
    list.append(node);
  }
  if (atEnd || drawn.call !== call.id) list.scrollTop = list.scrollHeight;
  drawn = { call: call.id, turns: call.turns.length, signals: call.signals.length };
}

function drawTrace(call) {
  const [width, height, left, right] = [260, 96, 4, 64];
  const y = (risk) => 6 + (1 - risk) * (height - 12);
  const points = [0, ...call.risk_trace];
  const step = (width - left - right) / Math.max(points.length - 1, 4);
  const x = (index) => left + index * step;
  const path = points
    .map((risk, i) => (i ? `H${x(i)}V${y(risk)}` : `M${x(0)} ${y(risk)}`))
    .join("");
  const last = points.length - 1;
  const note = (index) =>
    index
      ? `After the caller's ${ordinal(index)} reply: ${percent(points[index])}`
      : "Every call starts at 0%";
  const svg = shape(
    "svg",
    {
      viewBox: `0 0 ${width} ${height}`,
      role: "img",
      "aria-label": `Risk after each reply: ${call.risk_trace.map(percent).join(", ") || "none yet"}`,
    },
    ...[
      [SUSPICIOUS_AT, "Suspicious"],
      [SCAM_AT, "Scam"],
    ].flatMap(([risk, name]) => [
      shape("line", { class: "trace-limit", x1: left, x2: width - right, y1: y(risk), y2: y(risk) }),
      shape("text", { x: width - right + 6, y: y(risk) + 4 }, name),
    ]),
    shape("path", { class: "trace-line", d: path }),
    shape("circle", { class: "trace-dot", cx: x(last), cy: y(points[last]), r: 5 }),
    ...points.map((_, i) => {
      const hit = shape("rect", {
        class: "trace-hit",
        x: x(i) - step / 2,
        y: 0,
        width: step,
        height,
      });
      hit.addEventListener("pointerenter", () => ($("trace-note").textContent = note(i)));
      return hit;
    }),
  );
  svg.addEventListener("pointerleave", () => ($("trace-note").textContent = note(last)));
  $("trace").replaceChildren(svg);
  $("trace-note").textContent = note(last);
  $("risk").textContent = percent(call.risk);
}

const ordinal = (n) => ["", "first", "second", "third", "fourth", "fifth"][n] ?? `${n}th`;

function drawEvidence(call) {
  drawTrace(call);
  $("signals").replaceChildren(
    ...call.signals.map((signal) =>
      element(
        "li",
        signal.hard ? "scam" : "suspicious",
        icon(signal.hard ? "scam" : "suspicious"),
        element("strong", "", signal.label),
        element("p", "note", signal.why),
      ),
    ),
  );
  $("no-signals").hidden = call.signals.length > 0;
  $("ai").hidden = state.brain === "offline" || !call.ai_reason;
  $("ai-reason").textContent = call.ai_reason ?? "";
  const delays = call.turns.map((turn) => turn.delay_ms).filter((delay) => delay !== null);
  const typical = delays.sort((a, b) => a - b)[Math.floor(delays.length / 2)];
  $("speed").textContent =
    typical === undefined ? "" : `First word ${(typical / 1000).toFixed(1)} s after the caller stops`;
  $("report").hidden = !call.outcome || !["scam", "suspicious"].includes(call.verdict);
}

function drawLines(call) {
  const live = !call.outcome;
  const demo = call.source === "demo";
  const consult = call.consult;
  const open = consult && consult.state !== "done";
  const talking = call.outcome === "connected" ? `Put through to ${consult?.name ?? person("owner")}` : "Call over";
  $("caller-state").textContent = live ? (open ? "On hold" : "Talking to SafeRing") : talking;
  $("person-name").textContent = consult ? `${consult.name}’s phone` : "Your phone";
  $("person-state").textContent = !consult
    ? live
      ? "Not rung"
      : "Never rang"
    : { ringing: "Ringing", live: "On the line", done: RESULTS[consult.result] }[consult.state];
  $("person-head").className = `lane-head ${consult?.state ?? ""}`;
  $("actions").hidden = !live;
  $("connect").hidden = Boolean(open);
  $("say").hidden = !demo || !live;
  $("handset").hidden = !demo || !open;
  $("ringing").hidden = consult?.state !== "ringing";
  $("live").hidden = consult?.state !== "live";
}

function drawTimer(call) {
  const until = call.ended_at ? new Date(call.ended_at) : new Date();
  const seconds = Math.max(0, Math.floor((until - new Date(call.started_at)) / 1000));
  $("timer").textContent =
    `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function draw() {
  drawRail();
  const call = state.call?.id === selected ? state.call : null;
  if (selected && !call && state.calls.some((item) => item.id === selected)) return;
  $("call").hidden = !call;
  $("empty").hidden = Boolean(call);
  if (!call) return;
  $("who").textContent = call.name ?? "Unknown caller";
  $("about").textContent = [
    call.name ? "Name given by the caller, not verified" : call.caller,
    call.purpose ? `“${call.purpose}”` : null,
  ]
    .filter(Boolean)
    .join(" · ");
  $("verdict").className = `verdict ${call.verdict}`;
  $("verdict-icon").setAttribute("href", `#i-${call.verdict}`);
  $("verdict-text").textContent = verdictText(call);
  $("outcome").textContent = call.outcome ? OUTCOMES[call.outcome] : "On the line";
  drawTimer(call);
  drawLines(call);
  drawTurns(call);
  drawEvidence(call);
}

setInterval(() => state?.call && !state.call.outcome && drawTimer(state.call), 1000);

// Demo calls

const demoPath = (id, action) => `/api/demo/calls/${id}/${action}`;
const act = (id, what, text = "") => send(demoPath(id, "person"), { do: what, text });

/** Play a scripted call, for as long as nobody takes over. */
async function play(scenario) {
  const turn = ++playing;
  let call = await send("/api/demo/calls");
  for (const step of scenario.steps) {
    const reading = call.turns.at(-1).text.length * 28;
    await pause(1100 + Math.min(reading, 3800));
    if (turn !== playing) return;
    if (step.who !== "caller" && call.consult?.state === "ringing") {
      call = await act(call.id, "answer");
      await pause(4200);
      if (turn !== playing) return;
    }
    if (call.outcome) return;
    if (step.who === "caller") call = await send(demoPath(call.id, "say"), { text: step.text });
    else call = await act(call.id, step.who === "key" ? "press" : "say", step.text);
  }
}

async function loadScenarios() {
  scenarios = await (await fetch("/api/scenarios")).json();
  $("scenarios").replaceChildren(
    ...scenarios.map((scenario) => {
      const button = element(
        "button",
        "",
        element("span", "", scenario.title),
        element("span", "note", scenario.note),
      );
      button.addEventListener("click", run(() => play(scenario)));
      return element("li", "", button);
    }),
  );
}

function onSubmit(form, input, action) {
  $(form).addEventListener("submit", run(async () => {
    const text = $(input).value.trim();
    if (!text) return;
    playing++;
    $(input).value = "";
    await action(text);
    $(input).focus();
  }));
}

function onClick(id, action) {
  $(id).addEventListener("click", run(async (event) => {
    playing++;
    await action(event);
  }));
}

$("empty-play").addEventListener("click", run(() => play(scenarios[0])));
onClick("blank", async () => {
  await send("/api/demo/calls");
  setTimeout(() => $("line").focus(), 300);
});
onSubmit("say", "line", (text) => send(demoPath(selected, "say"), { text }));
onSubmit("tell", "wish", (text) => act(selected, "say", text));
onClick("answer", () => act(selected, "answer"));
onClick("ignore", () => act(selected, "ignore"));
for (const button of $("keypad").children) {
  button.addEventListener("click", run(() => {
    playing++;
    return act(selected, "press", button.dataset.key);
  }));
}
onClick("connect", () => send(`/api/calls/${selected}/action`, { action: "connect" }));
onClick("end", () => send(`/api/calls/${selected}/action`, { action: "end" }));
$("available").addEventListener("change", run((event) =>
  send("/api/availability", { available: event.target.checked })));

function reportText(call) {
  const start = new Date(call.started_at);
  const said = call.turns.filter((turn) => turn.side === "caller");
  return [
    "Suspected fraud call",
    `Number: ${call.caller}`,
    `Time: ${start.toLocaleString()}`,
    `Name given: ${call.name ?? "none"}`,
    `Result: ${OUTCOMES[call.outcome]}, risk ${percent(call.risk)}`,
    "",
    "Warning signs:",
    ...call.signals.map((signal) => `- ${signal.label}: "${signal.quote}"`),
    "",
    "Transcript:",
    ...said.map((turn) => `${turn.speaker === "agent" ? "Assistant" : "Caller"}: ${turn.text}`),
  ].join("\n");
}
$("copy").addEventListener("click", run(async () => {
  await navigator.clipboard.writeText(reportText(state.call));
  $("copy").textContent = "Copied";
  setTimeout(() => ($("copy").textContent = "Copy report"), 1600);
}));

run(loadScenarios)();
follow();
