const $ = (id) => document.getElementById(id);
const STATES = { off: "止まっています", connecting: "つないでいます", idle: "どうぞ", hearing: "聞いています", thinking: "考えています", speaking: "話しています" };

let ctx = null, stream = null, ws = null, player = null;
let serverState = "idle", playing = false;
let units = new Map(); // id -> {text, model, aside}
let userTurn = null, assistantTurn = null, lastTiming = null;
let key = (name) => name;
let engine = "voicevox", live = null, liveState = "idle"; // live: a GPT-Live session (live.js)
// Nova Sonic: the room, which others join by the same address (?room=...). A new one if the address names none.
// Chosen as the page opens, so that asking for the voices can wake the room's container on the Runtime.
const room = (new URLSearchParams(location.search).get("room") || "").replace(/[^A-Za-z0-9_-]/g, "").slice(0, 64)
  || Array.from(crypto.getRandomValues(new Uint8Array(9)), (b) => (b % 36).toString(36)).join("");

function show() {
  const state = live ? liveState : !ws ? "off" : ws.readyState === 0 ? "connecting" : playing ? "speaking" : serverState;
  $("state").dataset.state = state;
  $("state-text").textContent = STATES[state];
}

// Which screen: "login", "lobby" (before a conversation) or "call".
function showScreen(name) {
  document.body.dataset.screen = name;
}

// How loud the microphone is, as a few bars beside the state.
const LEVEL = [0.55, 0.85, 1, 0.75, 0.5];
function level(peak) {
  const loud = Math.min(1, Math.sqrt(peak) * 1.4);
  [...$("meter").children].forEach((bar, i) => (bar.style.height = `${Math.max(3, Math.round(14 * loud * LEVEL[i]))}px`));
}

function addTurn(kind, text = "") {
  // Before a conversation, a problem is told on the lobby's card: the log is not in sight there.
  if (kind === "error" && document.body.dataset.screen !== "call") $("notice").textContent = text;
  const log = $("log");
  log.querySelector(".empty")?.remove();
  const turn = document.createElement("div");
  turn.className = `turn ${kind}`;
  const body = document.createElement("span");
  body.textContent = text;
  turn.append(body);
  log.append(turn);
  log.scrollTop = log.scrollHeight;
  return turn;
}

function setMeta(turn) {
  let meta = turn.querySelector(".meta");
  if (!meta) {
    meta = document.createElement("span");
    meta.className = "meta";
    turn.append(meta);
  }
  const models = turn.dataset.models || "";
  const wait = turn.dataset.wait ? ` ・ 待ち ${Number(turn.dataset.wait).toFixed(1)} 秒` : "";
  meta.innerHTML = "";
  const label = document.createElement("span");
  label.textContent = models;
  if (models.includes("opus")) label.className = "opus";
  meta.append(label, wait);
}

function onJSON(message) {
  if (message.type === "state") {
    serverState = message.state;
  } else if (message.type === "user") {
    if (!message.text) {
      if (userTurn?.classList.contains("tentative")) userTurn.remove();
      userTurn = null;
    } else {
      if (!userTurn) userTurn = addTurn("user tentative");
      userTurn.firstChild.textContent = message.text;
      roomHeard(userTurn, message.text);
      if (message.final) {
        userTurn.classList.remove("tentative");
        userTurn = null;
      }
    }
  } else if (message.type === "assistant_start") {
    assistantTurn = null;
    lastTiming = null;
  } else if (message.type === "timing") {
    lastTiming = message;
    $("timing").textContent = `待ち ${message.wait.toFixed(1)} 秒（認識 ${message.asr.toFixed(1)} 秒）`;
  } else if (message.type === "pause" || message.type === "resume" || message.type === "clear") {
    player.port.postMessage({ type: message.type });
    if (message.type === "clear") { units.clear(); roomHush(); }
  } else if (message.type === "error") {
    addTurn("error", message.message);
    serverState = "idle";
  }
  show();
}

function onAudio(buffer) {
  const length = new DataView(buffer).getUint32(0, true);
  const head = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, length)));
  const pcm = new Int16Array(buffer.slice(4 + length));
  const samples = new Float32Array(pcm.length);
  for (let i = 0; i < pcm.length; i++) samples[i] = pcm[i] / 32768;
  units.set(head.id, head);
  player.port.postMessage({ type: "push", id: head.id, samples }, [samples.buffer]);
}

function onPlayer({ data }) {
  if (data.type === "idle") {
    playing = false;
    if (serverState === "thinking") serverState = "idle";
  } else {
    const unit = units.get(data.id);
    if (!unit) return;
    if (data.type === "started") {
      playing = true;
      if (!unit.aside) {
        // The log shows what was actually said, as it is said.
        if (!assistantTurn) {
          assistantTurn = addTurn("assistant");
          if (lastTiming) assistantTurn.dataset.wait = lastTiming.wait;
        }
        assistantTurn.firstChild.textContent += unit.text;
        roomSaid(assistantTurn, assistantTurn.firstChild.textContent);
        const models = (assistantTurn.dataset.models || "").split(" → ").filter(Boolean);
        if (unit.model && !models.includes(unit.model)) models.push(unit.model);
        assistantTurn.dataset.models = models.join(" → ");
        setMeta(assistantTurn);
        $("log").scrollTop = $("log").scrollHeight;
      }
    } else if (data.type === "done") {
      units.delete(data.id);
    }
    if (ws?.readyState === 1) ws.send(JSON.stringify({ type: "played", id: data.id, done: data.type === "done" }));
  }
  show();
}

// A model that listens and speaks by itself (live.js), rather than this server's own pipeline.
const duplex = () => engine === "gpt-live" || engine.startsWith("nova-sonic");

async function start() {
  if (duplex()) return startLive();
  const device = $("mic").value;
  stream = await navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: device ? { exact: device } : undefined,
      channelCount: 1,
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });
  listMics();
  ctx = new AudioContext({ sampleRate: 24000 });
  await ctx.audioWorklet.addModule("worklets.js");
  const mic = new AudioWorkletNode(ctx, "mic", { numberOfInputs: 1, numberOfOutputs: 0 });
  ctx.createMediaStreamSource(stream).connect(mic);
  player = new AudioWorkletNode(ctx, "player", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] });
  player.connect(ctx.destination);
  player.port.onmessage = onPlayer;

  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    ws.send(JSON.stringify({
      type: "start",
      persona: $("persona").value,
      speaker: Number($("speaker").value),
      backchannel: $("backchannel").checked,
    }));
    show();
    mic.port.onmessage = ({ data }) => {
      level(data.peak);
      if (ws?.readyState === 1) ws.send(data.pcm);
    };
  };
  ws.onmessage = ({ data }) => (typeof data === "string" ? onJSON(JSON.parse(data)) : onAudio(data));
  ws.onclose = () => stop();
  serverState = "idle";
  show();
}

function stop() {
  if (live) return stopLive();
  const socket = ws;
  ws = null;
  if (socket && socket.readyState <= 1) socket.close();
  stream?.getTracks().forEach((track) => track.stop());
  ctx?.close();
  ctx = stream = player = null;
  playing = false;
  userTurn = assistantTurn = null;
  units.clear();
  leaveCall();
}

// Into the conversation: the log starts afresh (a room sends what was said before this page came in).
function enterCall() {
  $("notice").textContent = "";
  $("timing").textContent = "";
  $("log").replaceChildren(Object.assign(document.createElement("p"), {
    className: "empty", textContent: "話しかけてください。イヤホンの利用をおすすめします。",
  }));
  $("call").insertBefore($("log"), $("activity"));
  $("past").hidden = true;
  $("activity").querySelector("ol").replaceChildren();
  $("activity").hidden = true;
  if (inRoom()) showMembers([], null);
  showScreen("call");
  roomStart().catch((error) => console.warn("the room could not be drawn", error)); // the conversation goes on without it
  show();
}

// Back to the lobby, with what was said kept under the card; the room is asked again who is in it now.
function leaveCall() {
  level(0);
  roomStop();
  show();
  if (document.body.dataset.screen !== "call") return;
  $("log").querySelector(".empty")?.remove();
  if ($("log").children.length) {
    $("past").append($("log"));
    $("past").hidden = false;
  }
  showScreen("lobby");
  if (inRoom()) lookAtRoom();
}

async function listMics() {
  const select = $("mic"), chosen = select.value || localStorage.mic || "";
  const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput" && d.label);
  select.replaceChildren(new Option("既定のマイク", ""), ...devices.map((d) => new Option(d.label, d.deviceId)));
  if ([...select.options].some((o) => o.value === chosen)) select.value = chosen;
}

// What the server (or the room's container on the Runtime) answers: its voices, and for a room who is in it.
async function askSpeakers() {
  const direct = await directReady; // straight to the Runtime (direct.js), or this page's own server
  return direct ? directSpeakers(direct, room) : (await fetch(`api/speakers?room=${room}`)).json();
}

const inRoom = () => engine.startsWith("nova-sonic");

async function listSpeakers() {
  const { speakers, default: fallback, engine: name, persona, gate, room: present, signed } = await askSpeakers();
  // A meeting or a talk with one person: the server says whether it can be either, and how it would begin.
  $("gate-row").hidden = $("gate-call-row").hidden = !gate;
  if (gate) {
    for (const el of document.querySelectorAll(".gate-name")) el.textContent = `「${gate.name}」`;
    $("gate-call-row").title = `「${gate.name}」と呼ばれたときだけ答える`;
    setGate(localStorage.gate == null ? gate.on : localStorage.gate === "1");
  }
  // Each speech engine has its own voices, and a person to go with them.
  engine = name;
  // Which engine this page talks to, where it cannot be missed: several may be open side by side.
  const label = { "gpt-live": "GPT-Live", "nova-sonic": "Nova Sonic", "nova-sonic-voicevox": "Nova Sonic × VOICEVOX", polly: "Polly", voicevox: "VOICEVOX" }[engine] ?? engine;
  document.title = `${label} · Duplex Voice`;
  $("engine").textContent = label;
  $("backchannel-row").hidden = duplex(); // the model decides that itself
  $("transport-row").hidden = engine !== "gpt-live";
  showAccount(signed);
  if (inRoom()) showRoom(present); // a room, which others may come into
  key = (name) => (engine === "voicevox" ? name : `${name}.${engine}`);
  $("speaker").replaceChildren(...speakers.map((s) => new Option(s.name, s.id)));
  $("persona").value = localStorage[key("persona")] ?? persona;
  const chosen = localStorage[key("speaker")] ?? String(fallback);
  $("speaker").value = [...$("speaker").options].some((o) => o.value === chosen) ? chosen : String(fallback);
  $("enter").textContent = inRoom() ? "会話に入る" : "会話を始める";
  $("enter").disabled = false;
  showScreen("lobby");
}

$("enter").onclick = () => {
  if (ws || live) return;
  enterCall();
  start().catch((error) => {
    live ? liveEnd() : stop();
    addTurn("error", error.name === "NotAllowedError" ? "マイクの使用が許可されていません。" : String(error));
  });
};
$("end").onclick = () => stop();
// A browser names the microphones only once the page may use one.
let probing = false;
$("mic").onpointerdown = $("mic").onfocus = async () => {
  if ($("mic").options.length > 1 || stream || live || probing) return;
  probing = true;
  try {
    const probe = await navigator.mediaDevices.getUserMedia({ audio: true });
    probe.getTracks().forEach((track) => track.stop());
    await listMics();
  } catch {
    addTurn("error", "マイクの使用が許可されていないため、マイクの一覧を出せません。");
  } finally {
    probing = false;
  }
};
navigator.mediaDevices.ondevicechange = listMics;
$("mic").onchange = () => (localStorage.mic = $("mic").value);
$("speaker").onchange = () => (localStorage[key("speaker")] = $("speaker").value);
$("backchannel").onchange = () => (localStorage.backchannel = $("backchannel").checked ? "1" : "0");
$("persona").onchange = () => (localStorage[key("persona")] = $("persona").value);
$("name").onchange = () => { localStorage.name = $("name").value.trim(); };

// Who this page is: signed in (direct.js), shown in the bar; or, in a room on this page's own server, a name of its own.
function showAccount(signed) {
  $("account").hidden = !signed;
  if (signed) $("account-name").textContent = signed;
  $("name-row").hidden = Boolean(signed) || !inRoom();
  if (!signed) $("name").value = localStorage.name ?? "";
}

// The room, before the conversation begins: its name to pass on, and who is in it now.
function showRoom(present) {
  $("room-part").hidden = $("where").hidden = $("peoplebar").hidden = false;
  for (const el of document.querySelectorAll(".room-id")) el.textContent = room;
  // The address says the room from now on: a reload, or the link passed on, comes back to it.
  const params = new URLSearchParams(location.search);
  if (params.get("room") !== room) {
    params.set("room", room);
    history.replaceState(null, "", `${location.pathname}?${params}`);
  }
  showMembers(present?.members ?? [], present?.floor ?? null);
}

async function lookAtRoom() {
  try {
    const { room: present } = await askSpeakers();
    if (document.body.dataset.screen === "lobby") showMembers(present?.members ?? [], present?.floor ?? null);
  } catch {} // what was shown stays
}

// Who is in the room, as chips: whose voice the model is hearing marked with a dot, and this page as "you".
function showMembers(members, floor, me = null) {
  const chip = (name) => {
    const el = document.createElement("span");
    el.className = `person${name === floor ? " floor" : ""}${name === me ? " me" : ""}`;
    el.textContent = name + (name === me ? "（あなた）" : "");
    return el;
  };
  const nobody = () => Object.assign(document.createElement("span"), { className: "nobody", textContent: "まだ誰もいません" });
  for (const id of ["lobby-people", "people"]) $(id).replaceChildren(...(members.length ? members.map(chip) : [nobody()]));
}

async function copyLink(button) {
  const link = `${location.origin}${location.pathname}?room=${room}`;
  let copied = await navigator.clipboard?.writeText(link).then(() => true, () => false);
  if (!copied) { // not allowed here: the old way, through a selection
    const field = Object.assign(document.createElement("textarea"), { value: link });
    document.body.append(field);
    field.select();
    copied = document.execCommand("copy");
    field.remove();
  }
  button.textContent = copied ? "コピーしました" : "コピーできません";
  button.title = link;
  setTimeout(() => (button.textContent = "リンクをコピー"), 2000);
}
for (const button of document.querySelectorAll(".copy")) button.onclick = () => copyLink(button);
$("logout").onclick = async () => directLogout(await directReady);

// The meeting mode: chosen in the lobby, and switched in the conversation too (it changes at once).
function setGate(on) {
  $("gate").checked = $("gate-call").checked = on;
  localStorage.gate = on ? "1" : "0";
}
$("gate").onchange = () => setGate($("gate").checked);
$("gate-call").onchange = () => {
  setGate($("gate-call").checked);
  if (live?.events.readyState === "open") live.events.send(JSON.stringify({ type: "session.gate", on: $("gate").checked }));
};
$("transport").onchange = () => (localStorage.transport = $("transport").value);
$("transport").value = localStorage.transport === "webrtc" ? "webrtc" : "ws";
$("backchannel").checked = localStorage.backchannel !== "0";
listSpeakers().catch((error) => {
  showScreen("lobby");
  $("enter").textContent = "会話を始められません";
  addTurn("error", `声の一覧を取得できません: ${error}`);
});
listMics();
show();
