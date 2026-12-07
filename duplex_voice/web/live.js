// GPT-Live: the page talks to OpenAI's full-duplex voice model over WebRTC.
// This server starts the session and, when the voice model hands a question
// over, answers it with Claude Opus; the page passes the answer back to be said.

let liveTurns = []; // {role, text, el, start, end, wait}
const voiceName = () => (engine.startsWith("nova-sonic") ? "sonic" : engine); // who said it, under each answer
let liveQuiet = null, liveOpus = false, liveClosing = null;

function liveLog(line) {
  if (engine !== "gpt-live") return; // the Nova Sonic server sees the conversation itself, and logs it
  fetch("api/live/log", { method: "POST", body: JSON.stringify({ line }) }).catch(() => {});
}

function liveFlush(turn) {
  if (!turn || turn.logged || !turn.text.trim()) return;
  turn.logged = true;
  if (turn.role === "user") liveLog(`user       <- ${turn.text.trim()}`);
  else liveLog(`  ${turn.wait == null ? "    -" : turn.wait.toFixed(2).padStart(5)} s  [${turn.el.dataset.models}] ${turn.text.trim()}`);
}

function liveSaid(role, event) {
  let turn = liveTurns.at(-1);
  if (!turn || turn.role !== role || (event.turn != null && turn.id !== event.turn)) {
    liveFlush(turn);
    turn = { role, text: "", el: addTurn(role), start: event.start_ms, end: event.end_ms, id: event.turn };
    if (role === "assistant") {
      turn.el.dataset.models = voiceName();
      // How long after the user's last word the voice began, by the transcripts' own clocks.
      const heard = liveTurns.findLast((t) => t.role === "user");
      if (heard?.end != null && event.start_ms != null && event.start_ms > heard.end) {
        turn.wait = (event.start_ms - heard.end) / 1000;
        turn.el.dataset.wait = turn.wait;
      }
      setMeta(turn.el);
    }
    liveTurns.push(turn);
  }
  if (role === "assistant" && liveOpus) {
    liveOpus = false;
    turn.el.dataset.models = `${voiceName()} → opus`;
    setMeta(turn.el);
  }
  if (role === "user" && event.name) turn.el.dataset.name = event.name;
  if (role === "user" && turn.only) {
    // Until now only the other recognizer had heard it: its hearing goes below.
    turn.el.querySelector(".other").textContent = `Transcribe: ${turn.only}`;
    turn.text = turn.only = "";
  }
  turn.text += event.delta ?? "";
  if (event.end_ms != null) turn.end = event.end_ms;
  turn.el.firstChild.textContent = turn.text;
  $("log").scrollTop = $("log").scrollHeight;
  if (role === "assistant") {
    roomSaid(turn, turn.text, { opus: (turn.el.dataset.models ?? "").includes("opus") });
    if (engine === "gpt-live" && /[。！？!?]/.test(event.delta ?? "")) liveMoveSoon(); // Nova Sonic's server asks for itself
  }
  else roomHeard(turn, turn.text, turn.el.dataset.name);
  liveState = role === "user" ? "hearing" : "speaking";
  clearTimeout(liveQuiet);
  liveQuiet = setTimeout(() => { liveState = "idle"; show(); }, 1200);
  show();
}

// What the creature in the room is to do on what GPT-Live has just said (character.py, by Haiku): asked as a
// sentence ends (its words come a few characters at a time: asked on every pause, the same turn was asked again and
// again), one question at a time.
let liveMoveTimer = null, liveMoving = false;
function liveMoveSoon() {
  clearTimeout(liveMoveTimer);
  liveMoveTimer = setTimeout(async () => {
    if (liveMoving) return liveMoveSoon();
    liveMoving = true;
    try {
      const turns = liveTurns.slice(-6).map(({ role, text }) => ({ role, text }));
      const response = await fetch("api/live/move", { method: "POST", body: JSON.stringify({ turns }) });
      const moved = response.ok ? await response.json() : null;
      if (moved) roomEvent(moved);
    } catch {} // the conversation goes on without it
    finally { liveMoving = false; }
  }, 300);
}

async function liveDelegated(delegation) {
  if (delegation.target !== "client") return;
  const began = performance.now();
  liveState = "thinking";
  show();
  liveActivity({ text: "Opus に質問している", key: `ask-${delegation.id}` });
  // The event names no task: the transcript so far is what there is to answer.
  await new Promise((resolve) => setTimeout(resolve, 150)); // the last words' transcript may still be arriving
  const turns = liveTurns.map(({ role, text }) => ({ role, text }));
  const response = await fetch("api/live/delegate", { method: "POST", body: JSON.stringify({ turns }) });
  // One JSON line per part: the first sentence, then the rest. Each is handed over as it comes.
  const lines = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "", first = true;
  for (;;) {
    const { value, done } = await lines.read();
    if (done) break;
    pending += value;
    for (let end; (end = pending.indexOf("\n")) >= 0; pending = pending.slice(end + 1)) {
      const { text, activity } = JSON.parse(pending.slice(0, end));
      if (activity) { liveActivity({ text: activity }); continue; }
      if (first) liveActivity({ text: "Opus の答えが届いた。GPT-Live が伝える", key: `ask-${delegation.id}`, done: true });
      if (live?.events.readyState !== "open") return;
      liveOpus = true;
      live.events.send(JSON.stringify({
        type: "session.commentary.append", event_id: crypto.randomUUID(), delegation_id: delegation.id, content: text,
      }));
      if (first) $("timing").textContent = `opus ${((performance.now() - began) / 1000).toFixed(1)} 秒`;
      first = false;
    }
  }
}

// What goes on behind the voice (a question to opus, a search, a summary, a new connection), as the server tells it:
// a line each, and for what takes a while, how long it has been taking, so that waiting can be told from being stuck.
let liveDoing = new Map(); // key -> {el, began}
let liveTick = null;

function liveActivity({ text, key, done }) {
  const list = $("activity").querySelector("ol");
  $("activity").hidden = false;
  let doing = key ? liveDoing.get(key) : null;
  if (!doing) {
    const el = document.createElement("li");
    const at = document.createElement("time");
    at.textContent = new Date().toLocaleTimeString("ja-JP", { hour12: false });
    el.append(at, document.createElement("span"), document.createElement("b"));
    list.append(el);
    while (list.children.length > 200) list.firstChild.remove();
    doing = { el, began: performance.now() };
    if (key && !done) liveDoing.set(key, doing);
  }
  doing.el.children[1].textContent = text;
  doing.el.classList.toggle("busy", Boolean(key) && !done);
  if (key && done) {
    doing.el.children[2].textContent = `${((performance.now() - doing.began) / 1000).toFixed(1)} 秒`;
    liveDoing.delete(key);
  }
  list.scrollTop = list.scrollHeight;
  liveTicking();
}

function liveTicking() {
  const show = () => {
    for (const { el, began } of liveDoing.values()) el.children[2].textContent = `${((performance.now() - began) / 1000).toFixed(1)} 秒…`;
    roomThinking([...liveDoing.keys()].some((key) => key.startsWith("ask-"))); // a question with opus: off to the desk (room.js)
    $("busy").textContent = liveDoing.size ? `・ ${[...liveDoing.values()].at(-1).el.children[1].textContent.slice(0, 40)}` : "";
  };
  show();
  if (liveDoing.size && !liveTick) liveTick = setInterval(liveTicking, 100);
  else if (!liveDoing.size && liveTick) { clearInterval(liveTick); liveTick = null; }
}

// A second recognizer's hearing of a turn, shown under the voice model's own where they differ.
function liveHeard(event) {
  let turn = liveTurns.find((t) => t.role === "user" && t.id === event.turn);
  if (!turn) {
    // Something the voice model made nothing of: it is shown where it was said.
    turn = { role: "user", text: "", el: addTurn("user"), id: event.turn };
    liveTurns.push(turn);
  }
  if (event.name) turn.el.dataset.name = event.name;
  if (!turn.text || turn.only) {
    turn.only = turn.text = event.text;
    turn.el.firstChild.textContent = turn.text;
  }
  // Where the two differ, both are shown: neither is the better one throughout, and opus is given both.
  let other = turn.el.querySelector(".other");
  if (!other) {
    other = document.createElement("span");
    other.className = "other";
    turn.el.append(other);
  }
  other.textContent = event.same || turn.only ? "" : `Transcribe: ${event.text}`;
  $("log").scrollTop = $("log").scrollHeight;
}

// Who is in the room now that this page is too (app.js draws it).
let liveMe = null; // what the room calls this page
function liveRoom(event) {
  showMembers(event.members, event.floor, liveMe);
}

// The talk so far, for one who comes into a room where it has been going on: the last few turns,
// and, if there was more, a summary of it that comes after (room.summary).
let liveEarlier = null; // where that summary goes
function liveHistory(event) {
  liveEarlier = null;
  if (event.earlier) {
    liveEarlier = addTurn("summary", "前の話を要約しています…");
    liveEarlier.dataset.name = "ここまでの話";
  }
  for (const { role, text, name, id } of event.turns) {
    const el = addTurn(role, text);
    if (name) el.dataset.name = name;
    liveTurns.push({ role, text, el, id, logged: true });
  }
}

function liveSummary(event) {
  if (!liveEarlier) return;
  liveEarlier.firstChild.textContent = event.text || "前の話は要約できませんでした。";
  liveEarlier = null;
}

function liveEvent(event) {
  if (event.type === "room.members") return liveRoom(event);
  if (event.type === "room.history") return liveHistory(event);
  if (event.type === "room.summary") return liveSummary(event);
  if (event.type === "session.input_transcript.other") return liveHeard(event);
  if (event.type === "activity") return liveActivity(event);
  if (event.type === "character.state") return roomState(event); // where the creature is, the same for everyone (room.js)
  if (event.type === "session.input_transcript.delta") liveSaid("user", event);
  else if (event.type === "session.output_transcript.delta") liveSaid("assistant", event);
  else if (event.type === "opus") liveOpus = true; // the next words come from what opus found
  else if (event.type === "session.delegation.created") {
    liveDelegated(event.delegation).catch((error) => addTurn("error", `裏の係に聞けませんでした: ${error}`));
  } else if (event.type === "session.closed") {
    if (event.usage?.seconds != null) $("timing").textContent = `利用 ${Math.round(event.usage.seconds)} 秒`;
    liveLog(`live session closed: ${JSON.stringify(event.usage ?? {})} ${event.reason ?? ""}`);
    liveEnd();
  } else if (event.type === "error") {
    addTurn("error", `GPT-Live: ${event.error?.message ?? JSON.stringify(event)}`);
    liveLog(`live error: ${JSON.stringify(event.error ?? event)}`);
  } else if (event.type !== "session.started" && !event.type.endsWith(".appended") && event.type !== "session.usage.updated") {
    console.log(event);
  }
}

// How the voice is arriving: lost packets, and how much of what is played the
// browser made up (stretched or invented) to cover gaps.
async function liveStats(peer) {
  let line = "";
  for (const report of (await peer.getStats()).values()) {
    if (report.type === "inbound-rtp" && report.kind === "audio") {
      const total = report.totalSamplesReceived || 1;
      line += `audio in: lost ${report.packetsLost}/${report.packetsReceived} packets, jitter ${(report.jitter * 1000).toFixed(0)} ms, ` +
        `concealed ${(100 * report.concealedSamples / total).toFixed(1)}% (${report.concealmentEvents} times, silent ${(100 * report.silentConcealedSamples / total).toFixed(1)}%), ` +
        `stretched ${(100 * report.insertedSamplesForDeceleration / total).toFixed(1)}%, squeezed ${(100 * report.removedSamplesForAcceleration / total).toFixed(1)}%, ` +
        `buffer ${(1000 * report.jitterBufferDelay / (report.jitterBufferEmittedCount || 1)).toFixed(0)} ms`;
    } else if (report.type === "candidate-pair" && report.nominated) {
      line += `  | round trip ${((report.currentRoundTripTime ?? 0) * 1000).toFixed(0)} ms`;
    } else if (report.type === "codec" && report.mimeType?.startsWith("audio/")) {
      line += `  | ${report.mimeType} ${report.sdpFmtpLine ?? ""}`;
    }
  }
  if (line) liveLog(line);
}

// The same session over a WebSocket through this server: nothing is lost on
// the way, so the browser never has to patch over a gap. The voice arrives as
// one unbroken stream (silence included) and is played by the page's own player.
async function startLiveSocket() {
  const device = $("mic").value;
  const microphone = await navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: device ? { exact: device } : undefined,
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
    },
  });
  listMics();
  const context = new AudioContext({ sampleRate: 24000 });
  await context.audioWorklet.addModule("worklets.js");
  const mic = new AudioWorkletNode(context, "mic", { numberOfInputs: 1, numberOfOutputs: 0 });
  context.createMediaStreamSource(microphone).connect(mic);
  const out = new AudioWorkletNode(context, "player", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] });
  out.connect(context.destination);

  // GPT-Live sends its voice as it is to be heard, silence and all; Nova Sonic sends each
  // phrase at once, and says when what is waiting should be thrown away.
  const steady = engine === "gpt-live";
  roomFollow(!steady); // in a Nova Sonic room the server moves the creature, for everyone alike (room.js)
  // Nova Sonic: the page's room (app.js), written into the address so that it can be passed on.
  if (!steady && new URLSearchParams(location.search).get("room") !== room) {
    const params = new URLSearchParams(location.search);
    params.set("room", room);
    history.replaceState(null, "", `${location.pathname}?${params}`);
  }
  const direct = await directReady;
  const socket = direct && !steady
    ? await directSocket(direct, room)
    : new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/${steady ? "live" : `sonic?room=${room}`}`);
  socket.binaryType = "arraybuffer";
  const events = {
    get readyState() { return socket.readyState === 1 ? "open" : "closed"; },
    send: (text) => socket.send(text),
    close: () => socket.close(),
  };
  const session = (live = { microphone, events, meter: context });
  liveTurns = [];
  liveState = "connecting"; // until the session answers

  // What is waiting to be played: AHEAD seconds are kept ahead so a late chunk leaves no gap,
  // and when more than BEHIND has piled up, silence is skipped until it is caught up.
  const AHEAD = 0.25, BEHIND = 0.8;
  let id = 0, pushed = 0, since = 0, running = false, started = false;
  out.port.onmessage = ({ data }) => { if (data.type === "idle") running = false; };
  socket.onopen = () => socket.send(JSON.stringify({
    type: "start", persona: $("persona").value, voice: $("speaker").value, gate: $("gate-row").hidden ? undefined : $("gate").checked,
    room: steady ? undefined : room, name: $("name").value.trim() || undefined,
  }));
  socket.onmessage = ({ data }) => {
    if (typeof data === "string") {
      const event = JSON.parse(data);
      if (event.type === "session.started") {
        liveMe = event.name ?? null;
        started = true;
        liveState = "idle";
        show();
      } else if (event.type === "clear") {
        running = false;
        roomHush();
        return out.port.postMessage({ type: "clear" });
      }
      return liveEvent(event);
    }
    const pcm = new Int16Array(data);
    const samples = new Float32Array(pcm.length);
    let peak = 0;
    for (let i = 0; i < pcm.length; i++) {
      samples[i] = pcm[i] / 32768;
      peak = Math.max(peak, Math.abs(samples[i]));
    }
    if (!running) {
      running = true;
      pushed = AHEAD * 24000;
      since = context.currentTime;
      out.port.postMessage({ type: "push", id: id++, samples: new Float32Array(pushed) });
    }
    const waiting = pushed / 24000 - (context.currentTime - since);
    if (steady && waiting > BEHIND && peak < 0.003) return;
    pushed += samples.length;
    out.port.postMessage({ type: "push", id: id++, samples }, [samples.buffer]);
  };
  socket.onclose = () => live === session && liveEnd();
  mic.port.onmessage = ({ data }) => {
    level(data.peak);
    if (started && socket.readyState === 1) socket.send(data.pcm);
  };

  show();
}

async function startLive() {
  if (engine !== "gpt-live" || $("transport").value !== "webrtc") return startLiveSocket();
  const device = $("mic").value;
  const microphone = await navigator.mediaDevices.getUserMedia({
    audio: {
      deviceId: device ? { exact: device } : undefined,
      channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true,
    },
  });
  listMics();
  const peer = new RTCPeerConnection();
  const audio = new Audio();
  audio.autoplay = true;
  live = { peer, microphone, audio, events: peer.createDataChannel("oai-events") };
  liveTurns = [];
  liveState = "connecting"; // until the session answers
  peer.ontrack = (event) => {
    audio.srcObject = new MediaStream([event.track]);
    audio.play().catch(() => addTurn("error", "音声を再生できません。ページをクリックしてからもう一度始めてください。"));
  };
  for (const track of microphone.getAudioTracks()) peer.addTrack(track, microphone);
  live.events.onmessage = ({ data }) => liveEvent(JSON.parse(data));
  live.events.onclose = () => live?.peer === peer && liveEnd();

  // The level meter, which the other engines get from their microphone worklet.
  const meter = new AudioContext();
  const analyser = meter.createAnalyser();
  meter.createMediaStreamSource(microphone).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  live.meter = meter;
  live.frame = setInterval(() => {
    analyser.getFloatTimeDomainData(samples);
    const peak = samples.reduce((max, s) => Math.max(max, Math.abs(s)), 0);
    level(peak);
  }, 60);

  live.stats = setInterval(() => liveStats(peer).catch(() => {}), 15000);

  show();

  await peer.setLocalDescription(await peer.createOffer());
  if (peer.iceGatheringState !== "complete") {
    await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => reject(new Error("接続の準備が時間切れになりました。")), 10000);
      peer.addEventListener("icegatheringstatechange", () => {
        if (peer.iceGatheringState === "complete") { clearTimeout(timeout); resolve(); }
      });
    });
  }
  const response = await fetch("api/live/session", {
    method: "POST",
    body: JSON.stringify({ sdp: peer.localDescription.sdp, persona: $("persona").value, voice: $("speaker").value }),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error ?? response.status);
  if (live?.peer !== peer) return; // stopped meanwhile
  await peer.setRemoteDescription({ type: "answer", sdp: result.transport.sdp });
  liveState = "idle";
  show();
}

// Ask the session to end, so its usage is reported; then let go of everything.
function stopLive() {
  if (!live) return;
  if (live.peer) liveStats(live.peer).catch(() => {});
  if (live.events.readyState === "open" && !liveClosing) {
    live.events.send(JSON.stringify({ type: "session.close" }));
    liveClosing = setTimeout(liveEnd, 3000);
  } else {
    liveEnd();
  }
}

function liveEnd() {
  for (const { el } of liveDoing.values()) el.classList.remove("busy"); // nothing goes on once the conversation is over
  liveDoing.clear();
  liveTicking();
  clearTimeout(liveClosing);
  clearTimeout(liveQuiet);
  liveClosing = null;
  if (!live) return;
  const ended = live;
  live = null;
  liveFlush(liveTurns.at(-1));
  clearInterval(ended.frame);
  clearInterval(ended.stats);
  ended.meter?.close();
  ended.microphone.getTracks().forEach((track) => track.stop());
  ended.events.onclose = null;
  ended.events.close();
  ended.peer?.close();
  if (ended.audio) ended.audio.srcObject = null;
  leaveCall();
}
