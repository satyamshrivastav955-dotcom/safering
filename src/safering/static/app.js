import {
  $, OUTCOMES, VERDICTS, drawLines, element, icon, length, marked, pause, percent, plural, request,
  run as running, seconds, send, shape, when,
} from "./ui.js";

const AI_NAMES = {
  offline: "rules only, no AI",
  local: "free AI on this computer",
  claude: "Claude",
};
const RESULTS = {
  connect: "Took the call",
  decline: "Ended the call",
  message: "Asked for a message",
  no_answer: "Didn't answer",
  over: "Told why it ended",
};
const SUSPICIOUS_AT = 0.35;
const SCAM_AT = 0.6;

let state = null;
let selected = null;
let scenarios = [];
let playing = 0;
let drawn = { call: null, turns: 0, signals: 0 };

// Talking to the server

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
      take(await request(`/api/state?${query}`, { signal: waiting.signal }));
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

const run = (action) => running(action, report);

// Building the page

const verdictText = (call) =>
  call.outcome && call.verdict === "unknown" ? "Not enough to judge" : VERDICTS[call.verdict];
const person = (role) => state.people.find((item) => item.role === role)?.name;

function drawRail() {
  const demo = state.mode === "demo";
  const ai = AI_NAMES[state.brain] ?? AI_NAMES.offline;
  $("mode").textContent = demo ? `Demo on this computer, ${ai}` : "Answering your phone";
  $("available").checked = state.available;
  $("available-text").textContent = state.available
    ? `Rings ${state.people.map((item) => item.name).join(" or ")}`
    : "Takes messages only";
  $("demo").hidden = !demo;
  $("start").hidden = !selected;
  $("family-open").href = state.family_link;
  $("family-copy").hidden = demo;
  const asks = person("guardian") ?? person("owner");
  $("family-note").textContent = demo
    ? `What ${asks} sees when a suspicious caller is on hold.`
    : `${asks} can question suspicious callers from a phone screen. Only share this link with ` +
      "people you trust.";
  const guardian = person("guardian");
  $("empty-text").textContent = guardian
    ? `When SafeRing recognises a scam, the call ends before any phone rings. If a caller only ` +
      `seems suspicious, ${guardian} questions them through SafeRing while they wait on hold. ` +
      `${person("owner")}’s phone rings only for callers with no warning signs.`
    : `When SafeRing recognises a scam, the call ends before any phone rings. ${person("owner")} ` +
      "can question every other caller through SafeRing while they wait on hold.";
  drawLines($("empty-lines"), {
    caller: { name: "Unknown caller", state: "On hold", on: true },
    person: { name: guardian ?? person("owner"), state: "Asks the questions", on: true },
    owner: guardian ? { name: `${person("owner")}’s phone`, state: "Hasn’t rung", rung: false } : null,
    verdict: "suspicious",
    flow: "out",
  });

  const count = (outcome) => state.calls.filter((call) => call.outcome === outcome).length;
  $("tally").textContent = state.calls.length
    ? `${plural(count("scam_blocked"), "scam", "scams")} ended, ${count("connected")} put through, ` +
      `${plural(state.calls.length, "call", "calls")} in total`
    : "Calls appear here as they come in.";
  $("calls").replaceChildren(
    ...state.calls.map((call) => {
      const button = element(
        "button",
        `call-row ${call.verdict}`,
        icon(call.verdict),
        element("span", "", call.name ?? "Unknown caller"),
        element("time", "", when(call.started_at)),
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
    ? ["Pressed ", element("kbd", "", turn.text)]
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

/** Which way words are travelling between the two lines at this moment. */
function flowOf(call) {
  if (call.outcome || call.consult?.state !== "live") return null;
  if (call.speaking) return "out";
  const last = call.turns.at(-1);
  if (!last?.relayed) return null;
  return last.side === "caller" ? "out" : "in";
}

function drawDiagram(call) {
  const { consult } = call;
  const live = !call.outcome;
  const owner = person("owner");
  const others = consult && consult.name !== owner;
  const onLine = consult?.state === "live" || (consult?.result === "connect" && !live);
  drawLines($("call-lines"), {
    caller: {
      name: call.name ?? "Caller",
      state: $("caller-state").textContent,
      on: live || call.outcome === "connected",
    },
    person: { name: consult?.name ?? owner, state: $("person-state").textContent, on: onLine },
    owner: others ? { name: `${owner}’s phone`, state: "Hasn’t rung", rung: false } : null,
    verdict: call.verdict,
    flow: flowOf(call),
    width: 290,
  });
}

function drawBoard(call) {
  const live = !call.outcome;
  const demo = call.source === "demo";
  const consult = call.consult;
  const open = consult && consult.state !== "done";
  const talking = call.outcome === "connected" ? "Put through" : "Call over";
  $("caller-state").textContent = live ? (open ? "On hold" : "Talking to SafeRing") : talking;
  $("person-name").textContent = `${consult?.name ?? person("owner")}’s line`;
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
  $("delete").hidden = live;
  drawDiagram(call);
}

const drawTimer = (call) => ($("timer").textContent = length(seconds(call)));

function draw() {
  drawRail();
  const call = state.call?.id === selected ? state.call : null;
  if (selected && !call && state.calls.some((item) => item.id === selected)) return;
  $("call").hidden = !call;
  $("call").classList.toggle("over", Boolean(call?.outcome));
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
  $("verdict-icon").setAttribute("href", `/static/icons.svg#${call.verdict}`);
  $("verdict-text").textContent = verdictText(call);
  $("outcome").textContent = call.outcome ? OUTCOMES[call.outcome] : "On the line";
  drawTimer(call);
  drawBoard(call);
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
  scenarios = await request("/api/scenarios");
  $("scenarios").replaceChildren(
    ...scenarios.map((scenario) => {
      const button = element(
        "button",
        "",
        icon("play"),
        element("strong", "", scenario.title),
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

$("delete").replaceChildren(icon("trash"), "Delete this call");
$("delete").addEventListener("click", () => {
  $("confirm").returnValue = "";
  $("confirm").showModal();
});
$("confirm").addEventListener("close", run(async () => {
  if ($("confirm").returnValue !== "delete") return;
  const id = selected;
  await request(`/api/calls/${id}`, { method: "DELETE" });
  if (selected === id) showStart();
}));
$("family-copy").addEventListener("click", run((event) =>
  copy(event.target, new URL(state.family_link, location.href).href)));

function showStart() {
  playing++;
  selected = null;
  wake();
}
$("start").addEventListener("click", showStart);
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
async function copy(button, text) {
  await navigator.clipboard.writeText(text);
  const label = button.textContent;
  button.textContent = "Copied";
  button.disabled = true;
  await pause(1600);
  button.textContent = label;
  button.disabled = false;
}
$("copy").addEventListener("click", run(() => copy($("copy"), reportText(state.call))));

run(loadScenarios)();
follow();
