// Shared by the dashboard and the family app.
// What callers say is untrusted, so everything is written with textContent, never as HTML.
export const $ = (id) => document.getElementById(id);
export const pause = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export const VERDICTS = {
  unknown: "Checking",
  safe: "No warning signs",
  suspicious: "Suspicious",
  scam: "Scam",
};
export const OUTCOMES = {
  scam_blocked: "Ended by SafeRing",
  connected: "Put through",
  message_taken: "Message taken",
  declined: "Declined",
  ended_by_owner: "Ended from the dashboard",
  caller_left: "Caller hung up",
  no_reply: "Nobody spoke",
  failed: "Connection failed",
};

export async function request(path, { method = "GET", body, headers = {}, signal } = {}) {
  const response = await fetch(path, {
    method,
    signal,
    cache: "no-store",
    headers: {
      ...(method === "GET" ? {} : { "Content-Type": "application/json", "X-SafeRing": "1" }),
      ...headers,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 204) return null;
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(
      typeof result.detail === "string" ? result.detail : "That didn't work. Please try again.",
    );
    error.status = response.status;
    throw error;
  }
  return result;
}
export const send = (path, body = {}, headers = {}) =>
  request(path, { method: "POST", body, headers });

/** Wrap an event handler, so whatever goes wrong is shown and never lost. */
export function run(action, report) {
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

export function element(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

export function shape(tag, attributes, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  node.append(...children);
  return node;
}

export const icon = (name) =>
  shape(
    "svg",
    { class: "icon", "aria-hidden": "true" },
    shape("use", { href: `/static/icons.svg#${name}` }),
  );

export const percent = (risk) => `${Math.round(risk * 100)}%`;
export const plural = (count, one, many) => `${count} ${count === 1 ? one : many}`;
export const length = (seconds) =>
  `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;

export function when(iso) {
  const date = new Date(iso);
  const time = date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(iso).setHours(0, 0, 0, 0)) / 864e5);
  if (days === 0) return time;
  if (days === 1) return `Yesterday, ${time}`;
  return `${date.toLocaleDateString([], { day: "numeric", month: "short" })}, ${time}`;
}

export function seconds(call) {
  const until = call.ended_at ? new Date(call.ended_at) : new Date();
  return Math.max(0, (until - new Date(call.started_at)) / 1000);
}

/** Mark the words that set off each warning sign. */
export function marked(text, signals) {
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

const PHONE = "M-3.800-7.200-2-3.400-3.600-1.800a10 10 0 0 0 5.400 5.400L3.400 2l3.800 1.800v2.400c0 .8-.7 1.400-1.500 1.300A13.600 13.600 0 0 1-7.500-5.700c-.1-.8.5-1.500 1.300-1.500z";

/**
 * Draw who is connected to whom.
 * `caller` and `person` are {name, state, on}. `flow` is "in" for an answer, "out" for a question.
 * `owner` is {name, state, rung}: the phone SafeRing keeps silent.
 * A smaller `width` keeps the words readable in a narrow column.
 */
export function drawLines(svg, { caller, person, owner, verdict = "unknown", flow = null, width = 360 }) {
  const [left, middle, right, y] = [58, width / 2, width - 58, 30];
  const tone = { suspicious: "dark", scam: "light", safe: "light" }[verdict] ?? "";
  const node = (x, at, className, glyph) => [
    shape("circle", { class: `node ${className}`, cx: x, cy: at, r: 18 }),
    shape("path", { class: `glyph ${glyph}`, d: PHONE, transform: `translate(${x} ${at}) scale(.95)` }),
  ];
  const label = (x, at, item) => [
    shape("text", { x, y: at }, item.name),
    shape("text", { class: "state", x, y: at + 16 }, item.state),
  ];
  const wire = (from, to, on) =>
    shape("path", { class: `wire ${on ? "open" : ""}`, d: `M${from} ${y}H${to}` });
  const spark = (from, to) =>
    shape("path", { class: `spark${flow ? " go" : ""}`, d: `M${from} ${y}H${to}` });
  const inward = flow === "in";
  svg.setAttribute("viewBox", `0 0 ${width} ${owner ? 132 : 90}`);
  svg.setAttribute("class", "lines");
  svg.setAttribute("role", "img");
  svg.setAttribute(
    "aria-label",
    [caller, person, owner].filter(Boolean).map((item) => `${item.name}: ${item.state}`).join(". "),
  );
  svg.replaceChildren(
    wire(left + 20, middle - 22, caller.on),
    wire(middle + 22, right - 20, person.on),
    ...(caller.on && person.on && flow
      ? inward
        ? [spark(left + 20, middle - 22), spark(middle + 22, right - 20)]
        : [spark(middle - 22, left + 20), spark(right - 20, middle + 22)]
      : []),
    ...node(left, y, `${caller.on ? "on" : ""} ${verdict}`, tone || (caller.on ? "" : "dim")),
    ...node(right, y, person.on ? "on" : "", person.on ? "" : "dim"),
    shape("circle", { class: "node safering", cx: middle, cy: y, r: 22 }),
    shape("path", {
      class: "glyph light",
      "stroke-width": 2.6,
      d: `M${middle - 7} ${y - 10}v20M${middle + 7} ${y - 10}v20M${middle - 7} ${y}h3.500M${middle + 3.5} ${y}h3.500`,
    }),
    shape("circle", { class: "glyph light", cx: middle, cy: y, r: 3.5 }),
    ...label(left, y + 36, caller),
    ...label(right, y + 36, person),
    ...(owner
      ? [
          shape("path", {
            class: `wire ${owner.rung ? "open" : "cut"}`,
            d: `M${middle} ${y + 28}V${y + 54}`,
          }),
          ...node(middle, y + 76, owner.rung ? "on" : "", owner.rung ? "" : "dim"),
          shape("text", { class: "beside", x: middle + 28, y: y + 73 }, owner.name),
          shape("text", { class: "state beside", x: middle + 28, y: y + 89 }, owner.state),
        ]
      : []),
  );
}
