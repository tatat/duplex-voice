// A conversation in a room, through the server (a WebSocket to it, or straight to the Runtime): the page sends its
// microphone, plays the voice that comes back and says what it has played. Which engine talks there (Nova Sonic,
// GPT-Live, or the server's own pipeline of a recognizer, Claude and a voice) is the server's; it keeps the
// conversation and moves the creature. GPT-Live can also be reached by the page itself over WebRTC: the server starts
// the session, the page asks it for Opus's answer and passes that back to be said, and passes on to it what it needs
// to know to move the creature.

import { mute, openMicrophone, openSound, toFloat } from "../audio";
import type { Conversation, Setup } from "../conversation";
import { directReady, directSocket } from "../direct";
import type { LiveEvent, LiveStart, Transcript } from "../protocol";
import { canUnpack, openPacker, type Packer, Unpacker } from "../opus";
import type { Engine } from "./engine";

/** A turn as the transcripts tell it, and its line in the log. */
interface Said {
  role: "user" | "assistant";
  text: string;
  key: number;
  start?: number;
  end?: number;
  id?: number;
  wait?: number;
  models?: string;
  name?: string;
  /** What only the other recognizer has heard so far. */
  only?: string;
  logged?: boolean;
}

/** Where events go to the session, whichever way it is reached. */
interface Channel {
  readonly readyState: string;
  send(text: string): void;
  close(): void;
  onclose: unknown;
}

// What this server reads of a session, to move the creature by (live.py, Creature): passed on to it where the
// session does not go through it.
const TOLD = new Set(["session.input_transcript.delta", "session.output_transcript.delta", "session.delegation.created"]);

// Before there is a way to the session.
const NONE: Channel = { readyState: "closed", send() {}, close() {}, onclose: null };

/** What a session holds, to be let go of when it ends. */
interface Session {
  microphone: MediaStream;
  events: Channel;
  meter?: AudioContext;
  peer?: RTCPeerConnection;
  /** Over WebRTC: the way to this server, which moves the creature (live.py, Creature), and what waits for it to open. */
  creature?: WebSocket;
  waiting?: string[];
  audio?: HTMLAudioElement;
  frame?: ReturnType<typeof setInterval>;
  stats?: ReturnType<typeof setInterval>;
  /** What packs this page's voice for the others in a room, and unpacks theirs. */
  codecs?: { close(): void }[];
  /** What ends the session if something does not come in time: its beginning, or a lost connection's return. */
  deadline?: ReturnType<typeof setTimeout>;
}

// A session over a socket answers once its server is ready, which on a container just started takes a while (it
// waits up to two minutes for VOICEVOX itself): after this long there is no answer coming.
const STARTED = 150_000;
// A peer connection that has lost its way often finds it again (another network): this long is given for it.
const RECONNECT = 8000;
// More of the voice than this waiting to be played is not a reply but a player that stood still (the page put away):
// it is dropped, not played minutes late.
const MOST = 90;

export class Live implements Engine {
  private live: Session | null = null;
  private dropped = false;
  private told = false; // the server has said what went wrong
  private turns: Said[] = [];
  private quiet: ReturnType<typeof setTimeout> | undefined;
  private closing: ReturnType<typeof setTimeout> | undefined;
  private opus = false; // the next words come from what opus found
  private talk = ""; // what this server calls its record of the conversation (live.py, TALKS), where it keeps one
  private me: string | null = null; // what the room calls this page
  private earlier: number | null = null; // where the summary of what came before goes
  // The conversation's end, for everything begun in it that waits on something (a question to the server, a timer):
  // an engine is one conversation, and nothing of it is to reach the page once it is over, or the next one.
  private over = new AbortController();

  constructor(private c: Conversation, private setup: Setup) {}

  // GPT-Live reached by the page itself (WebRTC). Through the server it is a room's engine, as Nova Sonic is.
  private get steady(): boolean {
    return this.setup.engine === "gpt-live" && !this.setup.inRoom;
  }

  // Who said it, under each answer.
  private get voice(): string {
    const { engine } = this.setup;
    return engine.startsWith("nova-sonic") ? "sonic" : engine === "gpt-live" ? engine : "haiku"; // (the first pipeline's fast model)
  }

  private log(line: string): void {
    if (!this.steady) return; // the Nova Sonic server sees the conversation itself, and logs it
    fetch("api/live/log", { method: "POST", body: JSON.stringify({ line }) }).catch(() => {});
  }

  private flush(turn: Said | undefined): void {
    if (!turn || turn.logged || !turn.text.trim()) return;
    turn.logged = true;
    if (turn.role === "user") this.log(`user       <- ${turn.text.trim()}`);
    else this.log(`  ${turn.wait == null ? "    -" : turn.wait.toFixed(2).padStart(5)} s  [${turn.models}] ${turn.text.trim()}`);
  }

  private said(role: Said["role"], event: Transcript): void {
    const { c } = this;
    const last = this.turns.at(-1);
    // A user's turn in a room is the one the server says it is (by its number), wherever its line is by now: someone
    // else's may have come after it, and more of this one comes still. Otherwise, the last line if it is this side's.
    let turn = role === "user" && event.turn != null
      ? this.turns.findLast((t) => t.role === "user" && t.id === event.turn)
      : last?.role === role ? last : undefined;
    if (!turn) {
      this.flush(last);
      turn = { role, text: "", key: c.addTurn(role), start: event.start_ms, end: event.end_ms, id: event.turn };
      if (role === "assistant") {
        turn.models = this.voice;
        // How long after the user's last word the voice began: as the server measured it, or (GPT-Live, which the
        // page hears directly) by the transcripts' own clocks.
        const heard = this.turns.findLast((t) => t.role === "user");
        if (event.wait_ms != null) turn.wait = Math.max(event.wait_ms, 0) / 1000;
        else if (heard?.end != null && event.start_ms != null && event.start_ms > heard.end) turn.wait = (event.start_ms - heard.end) / 1000;
        c.patchTurn(turn.key, { models: turn.models, wait: turn.wait });
      }
      this.turns.push(turn);
    }
    if (role === "assistant" && this.opus) {
      this.opus = false;
      turn.models = `${this.voice} → opus`;
    }
    if (role === "user" && event.name) turn.name = event.name;
    let other: string | undefined;
    if (role === "user" && turn.only) {
      // Until now only the other recognizer had heard it: its hearing goes below.
      other = `Transcribe: ${turn.only}`;
      turn.text = turn.only = "";
    }
    turn.text += event.delta ?? "";
    if (event.end_ms != null) turn.end = event.end_ms;
    c.patchTurn(turn.key, { text: turn.text, models: turn.models, name: turn.name, ...(other == null ? {} : { other }) });
    if (role === "assistant") c.scene.said(turn.key, turn.text, (turn.models ?? "").includes("opus"));
    else c.scene.heard(turn.key, turn.text, turn.name);
    c.setState(role === "user" ? "hearing" : "speaking");
    clearTimeout(this.quiet);
    this.quiet = setTimeout(() => c.setState("idle"), 1200);
  }

  private async delegated(delegation: { id: string; target: string }): Promise<void> {
    if (delegation.target !== "client") return;
    const { c } = this;
    const began = performance.now();
    c.setState("thinking");
    c.activity({ text: "Opus に質問している", key: `ask-${delegation.id}` });
    // The event names no task: the transcript so far is what there is to answer.
    await new Promise((resolve) => setTimeout(resolve, 150)); // the last words' transcript may still be arriving
    if (this.dropped) return;
    const turns = this.turns.map(({ role, text }) => ({ role, text }));
    let first = true;
    try {
      // Given up with the conversation: the server then asks opus no further.
      const response = await fetch("api/live/delegate", { method: "POST", body: JSON.stringify({ turns, talk: this.talk }), signal: this.over.signal });
      if (!response.ok || !response.body) throw new Error(`api/live/delegate ${response.status}`);
      // One JSON line per part: the first sentence, then the rest. Each is handed over as it comes.
      const lines = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let pending = "";
      for (;;) {
        const { value, done } = await lines.read();
        if (done || this.dropped) break;
        pending += value;
        for (let end; (end = pending.indexOf("\n")) >= 0; pending = pending.slice(end + 1)) {
          const { text, activity }: { text?: string; activity?: string } = JSON.parse(pending.slice(0, end));
          if (activity) { c.activity({ text: activity }); continue; }
          if (first) c.activity({ text: "Opus の答えが届いた。GPT-Live が伝える", key: `ask-${delegation.id}`, done: true });
          if (first) c.setTiming(`opus ${((performance.now() - began) / 1000).toFixed(1)} 秒`);
          first = false;
          if (this.live?.events.readyState !== "open") return;
          this.opus = true;
          const answer = JSON.stringify({
            type: "session.commentary.append", event_id: crypto.randomUUID(), delegation_id: delegation.id, content: text,
          });
          this.live.events.send(answer);
          this.aside(answer);
        }
      }
    } finally {
      // However it ended, the question is no longer being asked: without this its clock, and the creature at the
      // desk, would go on for the rest of the conversation.
      if (first && !this.dropped) c.activity({ text: "Opus の答えは届かなかった", key: `ask-${delegation.id}`, done: true });
      // The server is told too, in words of this page's own (the session knows none for it): the creature it sent
      // to the desk would otherwise sit there.
      const over = JSON.stringify({ type: "delegation.over", delegation_id: delegation.id });
      if (this.live?.creature) this.aside(over);
      else if (this.live?.events.readyState === "open") this.live.events.send(over);
    }
  }

  // What came in is read; what cannot be read leaves the conversation in no state to go on from.
  private read(handle: () => void): void {
    try {
      handle();
    } catch (error) {
      this.c.error(`サーバーからのメッセージを読めません: ${error}`);
      this.drop();
    }
  }

  // A second recognizer's hearing of a turn, shown under the voice model's own where they differ.
  private heard(event: Extract<LiveEvent, { type: "session.input_transcript.other" }>): void {
    const { c } = this;
    let turn = this.turns.find((t) => t.role === "user" && t.id === event.turn);
    if (!turn) {
      // Something the voice model made nothing of: it is shown where it was said.
      turn = { role: "user", text: "", key: c.addTurn("user"), id: event.turn };
      this.turns.push(turn);
    }
    if (event.name) turn.name = event.name;
    if (!turn.text || turn.only) turn.only = turn.text = event.text;
    // Where the two differ, both are shown: neither is the better one throughout, and opus is given both.
    c.patchTurn(turn.key, { text: turn.text, name: turn.name, other: event.same || turn.only ? "" : `Transcribe: ${event.text}` });
  }

  // The talk so far, for one who comes into a room where it has been going on: the last few turns,
  // and, if there was more, a summary of it that comes after (room.summary).
  private history(event: Extract<LiveEvent, { type: "room.history" }>): void {
    const { c } = this;
    this.earlier = event.earlier ? c.addTurn("summary", "前の話を要約しています…", { name: "ここまでの話" }) : null;
    for (const { role, text, name, id } of event.turns) {
      this.turns.push({ role, text, key: c.addTurn(role, text, { name }), id, logged: true });
    }
  }

  // To this server only, where the session does not go through it (WebRTC).
  private aside(text: string): void {
    const { creature, waiting } = this.live ?? {};
    if (creature?.readyState === 1) creature.send(text);
    // The session may be there first, and a question handed over before the way is open would never be known of:
    // kept until it is (the latest only, should it never open).
    else if (creature?.readyState === 0 && waiting) waiting.push(text) > 200 && waiting.shift();
  }

  private event(event: LiveEvent): void {
    const { c } = this;
    if (TOLD.has(event.type)) this.aside(JSON.stringify(event));
    if (event.type === "room.members") c.members(event, this.me);
    else if (event.type === "room.gate") c.gateNow(event.on);
    else if (event.type === "room.history") this.history(event);
    else if (event.type === "room.summary") {
      if (this.earlier != null) c.patchTurn(this.earlier, { text: event.text || "前の話は要約できませんでした。" });
      this.earlier = null;
    } else if (event.type === "session.input_transcript.other") this.heard(event);
    else if (event.type === "activity") c.activity(event);
    else if (event.type === "character.state") void c.scene.state(event); // where the creature is, the same for everyone
    else if (event.type === "session.input_transcript.delta") this.said("user", event);
    else if (event.type === "session.output_transcript.delta") this.said("assistant", event);
    else if (event.type === "opus") this.opus = true;
    else if (event.type === "talk.started") this.talk = event.id;
    else if (event.type === "session.delegation.created") {
      // (Given up because the conversation ended, it is nobody's problem.)
      this.delegated(event.delegation).catch((error) => this.dropped || c.error(`裏の係に聞けませんでした: ${error}`));
    } else if (event.type === "session.closed") {
      if (event.usage?.seconds != null) c.setTiming(`利用 ${Math.round(event.usage.seconds)} 秒`);
      this.log(`live session closed: ${JSON.stringify(event.usage ?? {})} ${event.reason ?? ""}`);
      this.drop();
    } else if (event.type === "error") {
      this.told = true;
      c.error(`${this.setup.label}: ${event.error?.message ?? JSON.stringify(event)}`);
      this.log(`live error: ${JSON.stringify(event.error ?? event)}`);
    } else if (event.type !== "session.started" && !(event.type as string).endsWith(".appended") && event.type !== "session.usage.updated") {
      console.log(event);
    }
  }

  // How the voice is arriving: lost packets, and how much of what is played the
  // browser made up (stretched or invented) to cover gaps.
  private async stats(peer: RTCPeerConnection): Promise<void> {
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
    if (line) this.log(line);
  }

  start(): Promise<void> {
    return this.steady ? this.startPeer() : this.startSocket();
  }

  // The session over a WebSocket through this server (or, for a room, straight to the Runtime): nothing is lost on
  // the way, so the browser never has to patch over a gap. The voice arrives as one unbroken stream (silence
  // included) and is played by the page's own player.
  private async startSocket(): Promise<void> {
    const { c } = this;
    const { settings } = c.view;
    const continuous = this.setup.engine === "gpt-live"; // its voice comes as it is to be heard, silence and all
    const microphone = await openMicrophone(c.mic, c.micGone);
    if (this.dropped) return microphone.getTracks().forEach((track) => track.stop());
    mute(microphone, c.view.muted); // as chosen while it was being opened
    // Held from here on, so that whatever ends the conversation, or goes wrong on the way into it, lets go of it.
    const session: Session = (this.live = { microphone, events: NONE });
    const gone = () => this.live !== session;
    void c.listMics();
    const sound = await openSound(microphone);
    if (gone()) return void sound.context.close();
    session.meter = sound.context;
    const direct = await directReady;
    if (gone()) return;
    // GPT-Live sends its voice as it is to be heard, silence and all; Nova Sonic sends each
    // phrase at once, and says when what is waiting should be thrown away.
    // In a room the others' voices come too, where this page asks for them: every frame then says first whose it is.
    // Sound goes packed (Opus) where the browser can: this page's microphone to the room, which unpacks it for the
    // model and passes it on as it is; and the others' voices to this page. (Found out before the socket is there:
    // once it is, nothing is waited for until it is listened to.)
    const voices = settings.voices;
    const codecs: { close(): void }[] = (session.codecs = []);
    let packer: Packer | null = null;
    {
      packer = await openPacker(
        (packet) => {
          if (started && socket.readyState === 1 && !c.view.muted && packer) socket.send(packet);
        },
        () => {
          packer = null; // samples from here on, and the room is told so before the first of them
          if (socket.readyState === 1) socket.send(JSON.stringify({ type: "session.packs", on: false }));
        },
      );
      if (gone()) return void packer?.close();
      if (packer) codecs.push(packer);
    }
    const unpacks = voices && (await canUnpack());
    if (gone()) return;
    const unpackers = new Map<number, Unpacker>(); // whose voice -> what unpacks it
    const socket = direct
      ? await directSocket(direct, c.room)
      : new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/sonic?room=${c.room}`);
    if (gone()) return socket.close(); // let go of while the socket's token was being got
    socket.binaryType = "arraybuffer";
    session.events = {
      get readyState() { return socket.readyState === 1 ? "open" : "closed"; },
      send: (text) => socket.send(text),
      close: () => socket.close(),
      onclose: null,
    };
    this.turns = [];
    c.setState("connecting"); // until the session answers

    // What is waiting to be played: AHEAD seconds are kept ahead so a late chunk leaves no gap,
    // and when more than BEHIND has piled up, silence is skipped until it is caught up.
    const AHEAD = 0.25, BEHIND = 0.8;
    let id = 0, pushed = 0, since = 0, running = false, started = false;
    // (Said of an earlier unit, after more was given: the player is not idle, and no quiet is put before the next.)
    // The voice in units, as the room marks them: what is pushed to the player after a mark is that unit's, and the
    // room is told when the first of it begins to be played and when the last of it has been.
    let unit = 0, opening = false, played = -1;
    const firsts = new Map<number, number>(); // the push a unit begins with -> the unit
    const lasts = new Map<number, number>(); // a unit -> the last push of it so far
    const ends = new Map<number, number>(); // the push a unit ends with -> the unit, once it has all been given
    let begun = 0; // the unit last said to have begun
    let cut = 0; // the unit that was coming when the page dropped what it had, until more of it comes or it ends
    const say = (of: number, done: boolean) => {
      if (!done) begun = of;
      if (socket.readyState === 1) socket.send(JSON.stringify({ type: "played", id: of, done }));
    };
    // What was given to the player is thrown away: of that, nothing more is said. `keep`: the room does not know
    // (the page's own doing), and goes on sending the unit it was on: what comes of it from here on is still its.
    const forget = (keep = false) => {
      if (keep) {
        // Those it will not play after all are said to be done with (the one still coming is not: more of it comes).
        for (const of of new Set([...lasts.keys(), ...ends.values()])) if (of !== unit) say(of, true);
        opening = unit !== 0 && begun !== unit;
        cut = lasts.has(unit) ? unit : cut;
      } else unit = cut = 0;
      firsts.clear(); lasts.clear(); ends.clear();
    };
    sound.onPlayer((event) => {
      if (event.type === "idle") {
        if (event.last === id - 1) running = false;
        return;
      }
      if (event.type === "started") {
        const of = firsts.get(event.id);
        if (of != null) say(of, false);
        firsts.delete(event.id);
        return;
      }
      played = event.id;
      const of = ends.get(event.id);
      if (of != null) say(of, true);
      ends.delete(event.id);
    });
    session.deadline = setTimeout(() => {
      if (this.live !== session || started) return;
      c.error("会話を始められませんでした（サーバーが答えません）。");
      this.drop();
    }, STARTED);
    socket.onopen = () => socket.send(JSON.stringify({
      // As chosen now, not as it was when the microphone was asked for: it may have been switched meanwhile.
      type: "start", persona: settings.persona, voice: settings.speaker, gate: this.setup.gate ? c.view.settings.gate : undefined,
      room: c.room, name: settings.name.trim() || undefined,
      voices: voices ? (unpacks ? "opus" : true) : undefined,
      opus: packer !== null || undefined, // (as it is now: one that failed before this is said never packed)
      backchannel: this.setup.nods ? settings.backchannel : undefined,
    } satisfies LiveStart));
    socket.onmessage = ({ data }) => this.read(() => {
      if (typeof data === "string") {
        const event: LiveEvent = JSON.parse(data);
        if (event.type === "session.started") {
          this.me = event.name ?? null;
          if (event.gate != null) c.gateNow(event.gate); // the room's, which one who came in later did not choose
          started = true;
          clearTimeout(session.deadline);
          if (c.view.muted) this.setMuted(true); // muted while the session was being begun: it is told now
          c.setState("idle");
        } else if (event.type === "clear") {
          running = false;
          forget(); // of what is thrown away, nothing more is said
          c.scene.hush();
          return sound.play({ type: "clear" });
        } else if (event.type === "pause" || event.type === "resume") {
          return sound.play({ type: event.type });
        } else if (event.type === "voice.unit") {
          if (!event.end) {
            unit = event.id;
            opening = unit !== 0;
          } else {
            const last = lasts.get(event.id);
            lasts.delete(event.id);
            if (last == null) {
              // None of it came, or it was thrown away; or the page dropped all it had of it, and is done with it.
              if (cut === event.id) say(event.id, true);
              cut = 0;
              return;
            }
            if (last <= played) say(event.id, true);
            else ends.set(last, event.id);
            if (unit === event.id) unit = 0;
          }
          return;
        }
        return this.event(event);
      }
      const from = voices ? new Uint8Array(data, 0, 1)[0] ?? 0 : 0;
      if (from) {
        // Somebody in the room: heard as it comes, whatever the model is saying.
        if (new Uint8Array(data, 1, 1)[0] === 0) return sound.hear(from, toFloat(new Int16Array(data.slice(2))).samples);
        let unpacker = unpackers.get(from);
        if (!unpacker) {
          unpackers.set(from, (unpacker = new Unpacker((samples) => sound.hear(from, samples))));
          codecs.push(unpacker);
        }
        return unpacker.unpack(data.slice(2));
      }
      const { samples, peak } = toFloat(new Int16Array(voices ? data.slice(1) : data));
      if (!running) {
        running = true;
        pushed = AHEAD * 24000;
        since = sound.context.currentTime;
        sound.play({ type: "push", id: id++, samples: new Float32Array(pushed) });
      }
      const waiting = pushed / 24000 - (sound.context.currentTime - since);
      if (continuous && waiting > BEHIND && peak < 0.003) return;
      if (waiting > MOST) {
        running = false;
        forget(true);
        sound.play({ type: "clear" });
        return; // this piece with the rest: the next begins afresh
      }
      pushed += samples.length;
      if (unit) {
        if (opening) firsts.set(id, unit);
        opening = false;
        lasts.set(unit, id);
        if (cut === unit) cut = 0;
      }
      sound.play({ type: "push", id: id++, samples });
    });
    socket.onclose = () => {
      if (this.live !== session) return;
      if (!started && !this.told) c.error("会話を始められませんでした（接続が閉じました）。"); // (unless the server said why)
      this.drop();
    };
    sound.onFrame(({ pcm, peak }) => {
      c.onLevel(peak);
      // Muted, the room is sent nothing (it has been told, and waits for nothing).
      if (!started || socket.readyState !== 1 || c.view.muted) return;
      if (packer) packer.pack(pcm);
      else socket.send(pcm);
    });
  }

  // GPT-Live over WebRTC: the browser carries the voice both ways, and plays it itself.
  private async startPeer(): Promise<void> {
    const { c } = this;
    const { settings } = c.view;
    const microphone = await openMicrophone(c.mic, c.micGone);
    if (this.dropped) return microphone.getTracks().forEach((track) => track.stop());
    mute(microphone, c.view.muted);
    // Held from here on, each thing as it is got, so that whatever goes wrong on the way lets go of what there is.
    const session: Session = (this.live = { microphone, events: NONE });
    void c.listMics();
    const peer = (session.peer = new RTCPeerConnection());
    const audio = (session.audio = new Audio());
    audio.autoplay = true;
    const channel = (session.events = peer.createDataChannel("oai-events"));
    this.turns = [];
    c.setState("connecting"); // until the session answers
    peer.ontrack = (event) => {
      audio.srcObject = new MediaStream([event.track]);
      audio.play().catch(() => c.error("音声を再生できません。ページをクリックしてからもう一度始めてください。"));
    };
    for (const track of microphone.getAudioTracks()) peer.addTrack(track, microphone);
    channel.onmessage = ({ data }) => this.read(() => this.event(JSON.parse(data)));
    // The creature's server, which this conversation passes by: told what is said (event), it says where the
    // creature is. Without it the conversation goes on, and the creature stays where it was.
    const creature = (session.creature = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/live/creature`));
    creature.onmessage = ({ data }) => this.read(() => this.event(JSON.parse(data)));
    session.waiting = [];
    creature.onopen = () => {
      session.waiting?.forEach((text) => creature.send(text));
      session.waiting = undefined;
    };
    channel.onclose = () => this.live === session && this.drop();
    // The channel can stay open while nothing gets through any more (the network changed, or went): the connection
    // itself says so.
    peer.onconnectionstatechange = () => {
      if (this.live !== session) return;
      const lost = () => {
        if (this.live !== session) return;
        c.error("GPT-Live との接続が切れました。");
        this.drop();
      };
      clearTimeout(session.deadline);
      if (peer.connectionState === "failed") lost();
      else if (peer.connectionState === "disconnected") session.deadline = setTimeout(lost, RECONNECT);
    };

    // The level meter, which the other engines get from their microphone worklet.
    const meter = (session.meter = new AudioContext());
    const analyser = meter.createAnalyser();
    meter.createMediaStreamSource(microphone).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    session.frame = setInterval(() => {
      analyser.getFloatTimeDomainData(samples);
      c.onLevel(samples.reduce((max, s) => Math.max(max, Math.abs(s)), 0));
    }, 60);
    session.stats = setInterval(() => this.stats(peer).catch(() => {}), 15000);

    await peer.setLocalDescription(await peer.createOffer());
    const { signal } = this.over;
    if (peer.iceGatheringState !== "complete" && !signal.aborted) {
      await new Promise<void>((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error("接続の準備が時間切れになりました。")), 10000);
        const settle = (how: () => void) => { clearTimeout(timeout); how(); };
        peer.addEventListener("icegatheringstatechange", () => {
          if (peer.iceGatheringState === "complete") settle(resolve);
        });
        signal.addEventListener("abort", () => settle(() => reject(signal.reason)), { once: true });
      });
    }
    signal.throwIfAborted(); // ended while it was being got ready: no session is asked for
    const response = await fetch("api/live/session", {
      method: "POST",
      body: JSON.stringify({ sdp: peer.localDescription!.sdp, persona: settings.persona, voice: settings.speaker }),
      signal,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error ?? response.status);
    if (this.live !== session) return; // stopped meanwhile
    await peer.setRemoteDescription({ type: "answer", sdp: result.transport.sdp });
    c.setState("idle");
  }

  setMuted(on: boolean): void {
    mute(this.live?.microphone, on);
    if (!this.steady && this.live?.events.readyState === "open") this.live.events.send(JSON.stringify({ type: "session.mute", on }));
  }

  setGate(on: boolean): void {
    if (this.live?.events.readyState === "open") this.live.events.send(JSON.stringify({ type: "session.gate", on }));
  }

  /** Ask the session to end, so its usage is reported; then let go of everything. */
  stop(): void {
    const { live } = this;
    if (!live) return this.drop();
    if (live.peer) this.stats(live.peer).catch(() => {});
    if (live.events.readyState === "open" && !this.closing) {
      live.events.send(JSON.stringify({ type: "session.close" }));
      this.closing = setTimeout(() => this.drop(), 3000);
    } else {
      this.drop();
    }
  }

  private release(): void {
    const ended = this.live;
    this.live = null;
    if (!ended) return;
    this.flush(this.turns.at(-1));
    clearInterval(ended.frame);
    clearInterval(ended.stats);
    clearTimeout(ended.deadline);
    void ended.meter?.close();
    ended.codecs?.forEach((codec) => codec.close());
    ended.microphone.getTracks().forEach((track) => track.stop());
    ended.events.onclose = null;
    ended.events.close();
    ended.peer?.close();
    if (ended.creature) ended.creature.onmessage = null;
    ended.creature?.close();
    if (ended.audio) ended.audio.srcObject = null;
  }

  drop(): void {
    if (this.dropped) return;
    this.dropped = true;
    this.over.abort();
    clearTimeout(this.closing);
    clearTimeout(this.quiet);
    this.release();
    this.c.left(this);
  }
}
