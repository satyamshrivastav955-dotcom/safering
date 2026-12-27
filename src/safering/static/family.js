import {
  $, OUTCOMES, VERDICTS, drawLines, element, icon, length, marked, pause, plural, request, seconds,
  send, when,
} from "./ui.js";

const SCREENS = ["landing", "home", "screening", "ringing", "live", "result"];
const PRACTICE_PAGE = location.pathname.startsWith("/practice");
const SKIPPED = new Set();

// The key arrives once, in the link, and then stays on this phone.
if (!PRACTICE_PAGE && location.hash.length > 20) {
  store("family-key", location.hash.slice(1));
  history.replaceState(null, "", location.pathname);
}
const headers = () => {
  const key = load("family-key");
  return key ? { "X-Family-Key": key } : {};
};

// Private browsing can switch storage off. The app still works, it just forgets.
function store(name, value) {
  try {
    localStorage.setItem(name, value);
  } catch {}
}
function load(name) {
  try {
    return localStorage.getItem(name);
  } catch {
    return null;
  }
}

let screen = null;
let family = null;
/** The call on screen: {practice, call, result, owner, person, suggestions, version} */
let current = null;
let shown = 0;
let used = new Set();
let past = null;

// Sound: a ring tone, and SafeRing's voice from the browser itself

let soundOn = load("sound") !== "off";
let audio = null;
let ringer = null;

function drawSound() {
  $("sound").replaceChildren(icon(soundOn ? "sound-on" : "sound-off"));
  $("sound").setAttribute("aria-label", soundOn ? "Turn sound off" : "Turn sound on");
  $("sound").setAttribute("aria-pressed", String(soundOn));
}

function ring(on) {
  clearInterval(ringer);
  ringer = null;
  if (!on) return;
  const once = () => {
    navigator.vibrate?.([400, 200, 400]);
    if (!soundOn) return;
    // Browsers only allow sound after a tap. Without one, the ring is silent.
    audio ??= new AudioContext();
    if (audio.state === "suspended") audio.resume();
    for (const start of [0, 0.6]) {
      const at = audio.currentTime + start;
      const volume = audio.createGain();
      volume.gain.setValueAtTime(0, at);
      volume.gain.linearRampToValueAtTime(0.09, at + 0.02);
      volume.gain.setValueAtTime(0.09, at + 0.38);
      volume.gain.linearRampToValueAtTime(0, at + 0.4);
      volume.connect(audio.destination);
      for (const pitch of [400, 450]) {
        const tone = audio.createOscillator();
        tone.frequency.value = pitch;
        tone.connect(volume);
        tone.start(at);
        tone.stop(at + 0.42);
      }
    }
  };
  once();
  ringer = setInterval(once, 3000);
}

function voice(language) {
  const voices = speechSynthesis.getVoices().filter((item) => item.lang.startsWith(language));
  return (
    voices.find((item) => item.lang.replace("_", "-") === `${language}-IN`) ??
    voices.find((item) => item.localService) ??
    voices[0]
  );
}

function speak(text) {
  if (!soundOn || !("speechSynthesis" in window)) return;
  const line = new SpeechSynthesisUtterance(text);
  const language = /[\u0900-\u097f]/.test(text) ? "hi" : "en";
  line.lang = `${language}-IN`;
  line.voice = voice(language) ?? null;
  line.rate = 1.05;
  speechSynthesis.speak(line);
}
const hush = () => "speechSynthesis" in window && speechSynthesis.cancel();

// Moving between screens

function show(name) {
  if (screen === name) return;
  screen = name;
  for (const id of SCREENS) $(id).hidden = id !== name;
  document.body.className = name === "ringing" ? "ringing-now" : "";
  ring(name === "ringing");
  $("back").hidden = !(name === "result" && past) && !(name === "landing" && family);
  $("kind").textContent = current?.practice || PRACTICE_PAGE ? "Practice call" : "";
  $(name).querySelector("h1")?.focus({ preventScroll: true });
  scrollTo(0, 0);
}

function problem(error) {
  $("problem").textContent = error?.message ?? "";
  $("problem").hidden = !error;
}

function run(action) {
  return async (event) => {
    event?.preventDefault();
    try {
      problem(null);
      await action(event);
    } catch (error) {
      problem(error instanceof TypeError ? new Error("No connection. Please try again.") : error);
    }
  };
}

function label(id, name, text) {
  $(id).replaceChildren(icon(name), text);
}

// Reading a call the way the person experiences it

/** Turn both phone lines into one conversation, without SafeRing repeating itself. */
function conversation(call) {
  const start = call.turns.findIndex((turn) => turn.side === "person");
  if (start < 0) return [];
  const items = [];
  call.turns.slice(start).forEach((turn, i, turns) => {
    const before = turns[i - 1];
    if (turn.side === "person") {
      const ready = current?.suggestions.find((item) => item.text === turn.text);
      const pressed = turn.speaker === "person" && /^[0-9*#]$/.test(turn.text);
      if (pressed || turn.relayed) return;
      if (turn.speaker === "person") items.push({ who: "you", text: ready?.label ?? turn.text });
      // "Passing that on now" is shown on the question itself.
      else if (!(before?.relayed && before.side === "caller")) {
        items.push({ who: "safering", text: turn.text });
      }
    } else if (turn.speaker === "caller") {
      items.push({ who: "caller", text: turn.text });
    } else if (turn.relayed) {
      const question = items.findLast((item) => item.who === "you");
      if (question) question.asked = turn.text;
    }
  });
  return items;
}

const openingOf = (call) => {
  const start = call.turns.findIndex((turn) => turn.side === "person");
  return start < 0 ? call.turns : call.turns.slice(0, start);
};

function itemNode(item, call, isNew = false) {
  const names = { you: "You", caller: "The caller", safering: "SafeRing" };
  return element(
    "li",
    `${item.who}${isNew ? " new" : ""}`,
    element("span", "name", names[item.who]),
    element("p", "", ...(item.who === "caller" ? marked(item.text, call.signals) : [item.text])),
    item.asked ? element("span", "asked", `The caller heard: “${item.asked}”`) : null,
  );
}

function openingNode(turn, call, isNew) {
  const who = turn.speaker === "caller" ? "caller" : "safering";
  return itemNode({ who, text: turn.text }, call, isNew);
}

const waitingForAnswer = (call) => {
  const items = conversation(call);
  return !call.outcome && items.at(-1)?.who === "you" && Boolean(items.at(-1).asked);
};

// Drawing each screen

function linesFor(call, asking) {
  const owner = current.owner;
  const over = Boolean(call.outcome);
  const answered = conversation(call).at(-1)?.who === "caller";
  return {
    caller: { name: "Caller", state: over ? "Gone" : asking ? "Thinking" : "On hold", on: !over },
    person: { name: "You", state: over ? "Done" : "On the line", on: !over },
    owner: { name: `${owner}’s phone`, state: "Hasn’t rung", rung: false },
    verdict: call.verdict,
    flow: over ? null : asking ? "out" : answered && fresh ? "in" : null,
  };
}

let fresh = false;
function drawLive() {
  const { call, suggestions } = current;
  const items = conversation(call);
  const list = $("talk");
  const asking = waitingForAnswer(call);
  if (items.length > shown) {
    fresh = true;
    setTimeout(() => {
      fresh = false;
      if (current?.call.id === call.id && screen === "live") {
        drawLines($("live-lines"), linesFor(current.call, waitingForAnswer(current.call)));
      }
    }, 1600);
  }
  list.replaceChildren(
    ...items.map((item, i) => itemNode(item, call, i >= shown)),
    ...(asking
      ? [element("li", "waiting", element("p", "", "Waiting for an answer"))]
      : []),
  );
  if (items.length > shown || asking) list.scrollTop = list.scrollHeight;
  shown = items.length;
  drawLines($("live-lines"), linesFor(call, asking));
  $("signs").replaceChildren(...call.signals.map(signNode));
  $("chips").replaceChildren(
    ...suggestions
      .filter((item) => !used.has(item.text))
      .map((item) => {
        const button = element("button", "", item.label);
        button.type = "button";
        button.addEventListener("click", run(() => ask(item.text)));
        return button;
      }),
  );
  $("chips").hidden = !$("chips").childElementCount;
}

const signNode = (signal) =>
  element(
    "li",
    signal.hard ? "scam" : "suspicious",
    icon(signal.hard ? "scam" : "suspicious"),
    element("strong", "", signal.label),
    element("p", "note", signal.why),
  );

function drawRinging() {
  const { call, owner } = current;
  $("ringing-text").textContent =
    `Someone wants to reach ${owner}. ${owner}’s phone hasn’t rung. SafeRing noticed:`;
  $("ringing-signs").replaceChildren(
    ...call.signals.slice(0, 3).map((signal) => element("li", "", signal.label)),
  );
}

function drawResult() {
  const { call, result, owner, practice } = current;
  const verdict = practiceVerdict(call, result, owner);
  $("verdict-panel").className = `verdict-panel ${verdict.tone}`;
  $("result-title").textContent = verdict.title;
  $("result-text").textContent = verdict.text;
  const asked = conversation(call).filter((item) => item.asked).length;
  const facts = [
    ["0", `rings on ${owner}’s phone`],
    [String(asked), asked === 1 ? "question asked" : "questions asked"],
    [length(seconds(call)), "call length"],
  ];
  $("facts").replaceChildren(
    ...facts.map(([value, name]) =>
      element("div", "", element("dt", "", name), element("dd", "", value)),
    ),
  );
  $("truth-block").hidden = !result;
  if (result) {
    $("truth-title").textContent = result.genuine
      ? `It really was ${result.who}`
      : `He called himself ${result.who}`;
    $("truth").textContent = result.truth;
  }
  const tone = result?.genuine ? "safe" : "scam";
  const signs = result
    ? result.tells.map((label) => ({ label, tone }))
    : call.signals.map(({ label, hard }) => ({ label, tone: hard ? "scam" : "suspicious" }));
  $("tells-block").hidden = !signs.length;
  $("tells-title").textContent = !result
    ? "What SafeRing noticed"
    : result.genuine
      ? "What you could have trusted"
      : "What gave it away";
  $("tells").replaceChildren(
    ...signs.map((sign) => element("li", sign.tone, icon(sign.tone), element("span", "", sign.label))),
  );
  $("missed-block").hidden = !result?.missed.length;
  $("missed").replaceChildren(
    ...(result?.missed ?? []).map((question) => element("li", "", `“${question}”`)),
  );
  $("whole-call").replaceChildren(
    ...openingOf(call).map((turn) => openingNode(turn, call, false)),
    ...conversation(call).map((item) => itemNode(item, call)),
  );
  label("next", "next", "Next caller");
  $("next").hidden = !practice;
  $("done").textContent = practice && !family ? "Back to the start" : "Done";
}

function practiceVerdict(call, result, owner) {
  if (result) {
    const tone = { right: "", safe: "safe-choice", wrong: "wrong" }[result.grade];
    return { tone, title: result.headline, text: result.text };
  }
  return (
    {
      scam_blocked: {
        tone: "",
        title: "SafeRing ended a scam.",
        text: `The caller asked for something no honest caller needs. ${owner} doesn’t have to do anything.`,
      },
      declined: { tone: "", title: "You ended the call.", text: `${owner} was never disturbed.` },
      connected: {
        tone: "safe-choice",
        title: "You took the call.",
        text: "Your phone is ringing with the caller now. Never share a code or send money.",
      },
      message_taken: {
        tone: "safe-choice",
        title: "SafeRing took a message.",
        text: "If you want to check, call the office back on a number you look up yourself.",
      },
    }[call.outcome] ?? {
      tone: "safe-choice",
      title: "The caller is gone.",
      text: `${owner} was never disturbed.`,
    }
  );
}

const inSentence = (text) => text[0].toLowerCase() + text.slice(1);

function drawHome() {
  const { owner, scams_ended: scams, calls, available } = family;
  $("home-title").textContent = available ? `${owner} is covered.` : "SafeRing is taking messages.";
  $("home-text").textContent = available
    ? `Unknown callers talk to SafeRing first. If one seems suspicious, this screen rings. ` +
      (scams ? `${plural(scams, "scam", "scams")} ended so far.` : "")
    : `${owner} has switched calls off for now, so nobody is rung.`;
  $("no-calls").hidden = calls.length > 0;
  $("calls").replaceChildren(
    ...calls.map((call) => {
      const button = element(
        "button",
        `bare ${call.verdict}`,
        icon(call.verdict),
        element(
          "span",
          "",
          element("strong", "", call.name ?? "Unknown caller"),
          element("span", "note", `${VERDICTS[call.verdict]}, ${inSentence(OUTCOMES[call.outcome] ?? "On the line")}`),
        ),
        element("time", "note", when(call.started_at)),
      );
      button.addEventListener("click", run(() => openPast(call.id)));
      return element("li", "", button);
    }),
  );
}

// Following what happens

function take(next) {
  // An answer can overtake an older one on the way here.
  if (current?.call.id === next.call.id && next.version < current.version) return;
  const spokenBefore = current?.call.id === next.call.id ? current.call.turns.length : null;
  current = next;
  const { call } = next;
  if (spokenBefore !== null && screen === "live") {
    for (const turn of call.turns.slice(spokenBefore)) {
      if (turn.side === "person" && turn.speaker === "agent") speak(turn.text);
    }
    const last = conversation(call).at(-1);
    if (last?.who === "caller" && !soundOn) $("announce").textContent = `The caller said: ${last.text}`;
  }
  if (screen === "screening") return;
  if (call.outcome) {
    drawResult();
    if (screen !== "result") finish();
  } else if (call.consult?.state === "live") {
    drawLive();
    show("live");
  } else if (call.consult?.state === "ringing" && !SKIPPED.has(call.id)) {
    drawRinging();
    show("ringing");
  }
}

let finishing = null;
function finish() {
  if (finishing === current.call.id) return;
  finishing = current.call.id;
  if (screen !== "live") return show("result");
  // Leave the caller's last words on screen for a moment, or the ending comes out of nowhere.
  drawLive();
  setTimeout(() => {
    if (current?.call.outcome) show("result");
  }, current.call.outcome === "scam_blocked" ? 2600 : 500);
}

async function followPractice(id) {
  while (current?.practice && current.call.id === id && !current.result) {
    try {
      const next = await request(`/api/practice/${id}?after=${current.version}`, { headers: headers() });
      if (current?.call.id !== id) return;
      take({ ...next, practice: true });
      problem(null);
    } catch (error) {
      if (error.status === 404) return;
      problem(new Error("Connection lost. Trying again."));
      await pause(1500);
    }
    await pause(60);
  }
}

async function followFamily() {
  let first = true;
  for (;;) {
    const query = new URLSearchParams();
    if (family && !first) query.set("after", family.version);
    if (current && !current.practice) query.set("call", current.call.id);
    try {
      const next = await request(`/api/family/state?${query}`, { headers: headers() });
      problem(null);
      first = false;
      const known = family?.asking;
      family = next;
      const inPractice = current?.practice;
      if (next.asking && next.asking !== known) alertInBackground(next);
      if (next.asking && !SKIPPED.has(next.asking) && current?.call.id !== next.asking) {
        // A real call always comes first, even in the middle of practice.
        past = null;
        finishing = null;
        shown = 0;
        used = new Set();
        current = null;
        if (next.call?.id !== next.asking) {
          first = true;
          current = { practice: false, call: { id: next.asking } };
          continue;
        }
      }
      if (next.call && !past && !inPractice && !SKIPPED.has(next.call.id)) {
        take({ ...next, practice: false });
      } else if (!current) {
        drawHome();
        show("home");
      } else if (screen === "home") {
        drawHome();
      }
    } catch (error) {
      if (error.status === 401) {
        problem(new Error("This app needs the family link. Ask for it, and open it on this phone."));
        return;
      }
      problem(new Error("Connection lost. Trying again."));
      await pause(1500);
    }
    await pause(60);
  }
}

async function alertInBackground({ asking, owner }) {
  if (!document.hidden || !("Notification" in window) || Notification.permission !== "granted") return;
  const worker = await navigator.serviceWorker?.ready;
  worker?.showNotification("Suspicious caller on hold", {
    body: `They want to reach ${owner}. Tap to question them.`,
    icon: "/static/icon-192.png",
    tag: asking,
    requireInteraction: true,
  });
}

// What the person can do

async function act(what, text = "") {
  const { practice, call } = current;
  const path = practice ? `/api/practice/${call.id}` : `/api/family/calls/${call.id}`;
  const reply = await send(path, { do: what, text }, headers());
  take(practice ? { ...reply, practice } : { ...current, call: reply });
}

async function ask(text) {
  hush();
  used.add(text);
  await act("say", text);
}

async function begin() {
  hush();
  const seen = JSON.parse(load("callers-met") ?? "[]");
  const next = await send("/api/practice", { seen }, headers());
  shown = 0;
  used = new Set();
  past = null;
  finishing = null;
  current = { ...next, practice: true };
  followPractice(next.call.id);
  await screening(next.call);
}

let skipped = null;
async function screening(call) {
  const list = $("first-words");
  list.replaceChildren();
  show("screening");
  const skip = new Promise((resolve) => (skipped = resolve));
  // The caller's words appear at about the speed someone would read them.
  for (const turn of openingOf(call)) {
    list.append(openingNode(turn, call, true));
    list.lastChild.scrollIntoView({ block: "end" });
    if ((await Promise.race([skip, pause(500 + turn.text.length * 17)])) === "skip") break;
  }
  if (current?.call.id !== call.id || screen !== "screening") return;
  screen = null;
  take(current);
}

function leave() {
  hush();
  if (current && !current.practice) SKIPPED.add(current.call.id);
  current = null;
  past = null;
  if (PRACTICE_PAGE) return show("landing");
  drawHome();
  show("home");
}

async function openPast(id) {
  const found = await request(`/api/family/state?call=${id}`, { headers: headers() });
  if (!found.call) throw new Error("This call was deleted.");
  if (!found.call.outcome) return SKIPPED.delete(id);
  past = id;
  current = { ...found, practice: false };
  drawResult();
  show("result");
}

// Speaking a question, where the browser can listen

function setUpMicrophone() {
  const Listener = window.SpeechRecognition ?? window.webkitSpeechRecognition;
  if (!Listener) return;
  $("mic").hidden = false;
  $("mic").replaceChildren(icon("mic"));
  $("mic").title = "Your browser turns your speech into text, and may use its maker’s servers for it";
  let listener = null;
  $("mic").addEventListener("click", () => {
    if (listener) return listener.stop();
    hush();
    listener = new Listener();
    listener.lang = "en-IN";
    listener.interimResults = true;
    $("mic").setAttribute("aria-pressed", "true");
    listener.onresult = (event) => {
      $("question").value = [...event.results].map((result) => result[0].transcript).join("");
      if (event.results[event.results.length - 1].isFinal) $("ask").requestSubmit();
    };
    listener.onerror = (event) => {
      if (["no-speech", "aborted"].includes(event.error)) return;
      problem(new Error("The microphone isn’t available here. Please type your question."));
    };
    listener.onend = () => {
      listener = null;
      $("mic").setAttribute("aria-pressed", "false");
    };
    listener.start();
  });
}

// Putting the page together

label("begin", "phone", "Start the call");
label("answer", "phone", "Answer");
label("end", "hang-up", "End the call");
label("message", "note", "Message");
label("take", "phone", "Take it");
$("send").replaceChildren(icon("send"));
$("back").replaceChildren(icon("back"));
document.querySelector(".pulse").append(icon("phone"));
document.querySelector(".card-link").append(icon("next"));
drawSound();
setUpMicrophone();
drawLines($("landing-lines"), {
  caller: { name: "Unknown caller", state: "On hold", on: true },
  person: { name: "You, as Meera", state: "Asking", on: true },
  owner: { name: "Asha’s phone", state: "Hasn’t rung", rung: false },
  verdict: "suspicious",
  flow: "out",
});

$("begin").addEventListener("click", run(begin));
$("next").addEventListener("click", run(begin));
$("done").addEventListener("click", leave);
$("back").addEventListener("click", leave);
$("skip").addEventListener("click", () => skipped?.("skip"));
$("answer").addEventListener("click", run(async () => {
  ring(false);
  await act("answer");
  speak(current.call.turns.findLast((turn) => turn.side === "person")?.text ?? "");
}));
$("ignore").addEventListener("click", run(async () => {
  // On a real call their phone may still be ringing, so only this screen goes quiet.
  if (current.practice) await act("ignore");
  else leave();
}));
for (const [id, key] of [["take", "1"], ["end", "2"], ["message", "3"]]) {
  $(id).addEventListener("click", run(() => {
    hush();
    return act("press", key);
  }));
}
$("ask").addEventListener("submit", run(async () => {
  const text = $("question").value.trim();
  if (!text) return;
  $("question").value = "";
  await ask(text);
}));
$("sound").addEventListener("click", () => {
  soundOn = !soundOn;
  store("sound", soundOn ? "on" : "off");
  if (!soundOn) hush();
  drawSound();
});

let installer = null;
addEventListener("beforeinstallprompt", (event) => {
  event.preventDefault();
  installer = event;
  $("install").hidden = false;
});
$("install").addEventListener("click", async () => {
  await installer?.prompt();
  installer = null;
  $("install").hidden = true;
});
if ("Notification" in window && Notification.permission === "default" && !PRACTICE_PAGE) {
  $("notify").hidden = false;
  $("notify").addEventListener("click", async () => {
    await Notification.requestPermission();
    $("notify").hidden = true;
  });
}
navigator.serviceWorker?.register("/sw.js").catch(() => {});

// Remember who was met, so that the next caller is someone new.
new MutationObserver(() => {
  const met = current?.result?.character;
  if ($("result").hidden || !met) return;
  const seen = JSON.parse(load("callers-met") ?? "[]");
  if (seen.at(-1) !== met) store("callers-met", JSON.stringify([...seen, met].slice(-30)));
}).observe($("result"), { attributes: true, attributeFilter: ["hidden"] });

if (PRACTICE_PAGE) {
  $("to-home").hidden = !load("family-key") && location.hostname !== "localhost" && location.hostname !== "127.0.0.1";
  show("landing");
} else {
  followFamily();
}
