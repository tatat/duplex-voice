const $ = (id) => document.getElementById(id);
const STATES = { off: "停止中", idle: "待機中", hearing: "聞いています", thinking: "考え中", speaking: "話しています" };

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
  const state = live ? liveState : !ws ? "off" : playing ? "speaking" : serverState;
  $("state").dataset.state = state;
  $("state").textContent = STATES[state];
}

function addTurn(kind, text = "") {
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
    if (message.type === "clear") units.clear();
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
    mic.port.onmessage = ({ data }) => {
      $("meter").firstElementChild.style.width = `${Math.min(100, Math.sqrt(data.peak) * 100)}%`;
      if (ws?.readyState === 1) ws.send(data.pcm);
    };
  };
  ws.onmessage = ({ data }) => (typeof data === "string" ? onJSON(JSON.parse(data)) : onAudio(data));
  ws.onclose = () => stop();
  serverState = "idle";
  $("toggle").textContent = "会話を終える";
  $("toggle").classList.add("on");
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
  $("meter").firstElementChild.style.width = "0";
  $("toggle").textContent = "会話を始める";
  $("toggle").classList.remove("on");
  show();
}

async function listMics() {
  const select = $("mic"), chosen = select.value || localStorage.mic || "";
  const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "audioinput" && d.label);
  select.replaceChildren(new Option("既定のマイク", ""), ...devices.map((d) => new Option(d.label, d.deviceId)));
  if ([...select.options].some((o) => o.value === chosen)) select.value = chosen;
}

async function listSpeakers() {
  const direct = await directReady; // straight to the Runtime (direct.js), or this page's own server
  $("toggle").disabled = Boolean(direct); // not before signing in: until then the page does not know whom it talks to
  const { speakers, default: fallback, engine: name, persona, gate } = direct
    ? await directSpeakers(direct, room)
    : await (await fetch(`api/speakers?room=${room}`)).json();
  $("toggle").disabled = false;
  // A meeting or a talk with one person: the server says whether it can be either, and how it would begin.
  $("gate-row").hidden = !gate;
  if (gate) {
    $("gate-name").textContent = `「${gate.name}」`;
    $("gate").checked = localStorage.gate == null ? gate.on : localStorage.gate === "1";
  }
  // Each speech engine has its own voices, and a person to go with them.
  engine = name;
  // Which engine this page talks to, where it cannot be missed: several may be open side by side.
  const label = { "gpt-live": "GPT-Live", "nova-sonic": "Nova Sonic", "nova-sonic-voicevox": "Nova Sonic × VOICEVOX", polly: "Polly", voicevox: "VOICEVOX" }[engine] ?? engine;
  document.title = `${label} · Duplex Voice`;
  document.querySelector("h1").textContent = `Duplex Voice · ${label}`;
  $("backchannel").closest("label").hidden = duplex(); // the model decides that itself
  $("transport-row").hidden = engine !== "gpt-live";
  $("name-row").hidden = !engine.startsWith("nova-sonic"); // a room: what the others see this one called
  $("name").value = localStorage.name ?? "";
  key = (name) => (engine === "voicevox" ? name : `${name}.${engine}`);
  $("speaker").replaceChildren(...speakers.map((s) => new Option(s.name, s.id)));
  $("persona").value = localStorage[key("persona")] ?? persona;
  const chosen = localStorage[key("speaker")] ?? String(fallback);
  $("speaker").value = [...$("speaker").options].some((o) => o.value === chosen) ? chosen : String(fallback);
}

$("toggle").onclick = () => {
  if (ws || live) return stop();
  start().catch((error) => {
    live ? liveEnd() : stop();
    addTurn("error", error.name === "NotAllowedError" ? "マイクの使用が許可されていません。" : String(error));
  });
};
// A browser names the microphones only once the page may use one.
$("settings").ontoggle = async () => {
  if (!$("settings").open || $("mic").options.length > 1 || stream) return;
  try {
    const probe = await navigator.mediaDevices.getUserMedia({ audio: true });
    probe.getTracks().forEach((track) => track.stop());
    await listMics();
  } catch {
    addTurn("error", "マイクの使用が許可されていないため、マイクの一覧を出せません。");
  }
};
navigator.mediaDevices.ondevicechange = listMics;
$("mic").onchange = () => (localStorage.mic = $("mic").value);
$("speaker").onchange = () => (localStorage[key("speaker")] = $("speaker").value);
$("backchannel").onchange = () => (localStorage.backchannel = $("backchannel").checked ? "1" : "0");
$("persona").onchange = () => (localStorage[key("persona")] = $("persona").value);
// Unlike the other settings, this one takes effect at once: who is in the room changes during a conversation.
$("name").onchange = () => { localStorage.name = $("name").value.trim(); };

$("gate").onchange = () => {
  localStorage.gate = $("gate").checked ? "1" : "0";
  if (live?.events.readyState === "open") live.events.send(JSON.stringify({ type: "session.gate", on: $("gate").checked }));
};
$("transport").onchange = () => (localStorage.transport = $("transport").value);
$("transport").value = localStorage.transport === "webrtc" ? "webrtc" : "ws";
$("backchannel").checked = localStorage.backchannel !== "0";
listSpeakers().catch((error) => addTurn("error", `声の一覧を取得できません: ${error}`));
listMics();
show();
