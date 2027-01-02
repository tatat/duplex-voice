// A conversation in a room, through the server (a WebSocket to it, or straight to the Runtime): the page sends its
// microphone, plays the voice that comes back and says what it has played. Which engine talks there (Nova Sonic,
// GPT-Live, or the server's own pipeline of a recognizer, Claude and a voice) is the server's; it keeps the
// conversation and moves the creature. With GPT-Live over WebRTC the voice goes between the page and the model by
// themselves: the page's offer goes to the room, the model's answer comes back from it, and so does all that is said.

import { mute, openMicrophone, openSound, toFloat } from "../audio";
import type { Conversation, Setup, Turn } from "../conversation";
import { roomSocket } from "../direct";
import type { Attachment, LiveEvent, LiveStart, StageEvent, Transcript } from "../protocol";
import { canUnpack, openPacker, type Packer, Unpacker } from "../opus";
import { CallOutput } from "../output";
import { Status } from "../status";
import { Units } from "../units";
import type { Engine } from "./engine";

/** A turn as the transcripts tell it, and its line in the log. */
interface Said {
  role: "user" | "assistant";
  text: string;
  key: number;
  id?: number;
  wait?: number;
  models?: string;
  name?: string;
  /** What only the other recognizer has heard so far. */
  only?: string;
}

/** What a session holds, to be let go of when it ends. */
interface Session {
  microphone: MediaStream;
  /** Which microphone that is, as it was asked for ("": the browser's own), and which is wanted. */
  device: string;
  wanted: string;
  /** While another microphone is taking its place: that one, and that this is going on. */
  coming?: MediaStream;
  switching?: boolean;
  /** How another microphone is put in its place. */
  rewire?: (microphone: MediaStream) => void | Promise<void>;
  /** What gives a call in another app this end of it, once there is a sound to give; and the one that does. */
  route?: () => CallOutput;
  output?: CallOutput;
  /** The way to the room. */
  socket?: WebSocket;
  meter?: AudioContext;
  peer?: RTCPeerConnection;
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
// The loudest of a piece of sound that is still silence.
const SILENT = 0.003;

/** Whether what has happened is a question given to the expert, or answered. */
const asking = (event: StageEvent): event is Extract<StageEvent, { name: "asking"; on: boolean }> => event.kind === "app" && event.name === "asking";

export class Live implements Engine {
  private live: Session | null = null;
  private dropped = false;
  private told = false; // the server has said what went wrong
  private turns: Said[] = [];
  private closing: ReturnType<typeof setTimeout> | undefined;
  private opus = false; // the next words come from what opus found
  private me: string | null = null; // what the room calls this page
  private earlier: number | null = null; // where the summary of what came before goes
  private offers = new Map<number, File>(); // the files offered to the room and not yet sent, by the number each was offered under
  private offered = 0;
  private links = new Map<number, (url: string | null, why?: string) => void>(); // the addresses asked for and not yet answered
  private broken = false; // something else has come into the log since the last line: what is said next is a new line
  // The conversation's end, for everything begun in it that waits on something (a question to the server, a timer):
  // an engine is one conversation, and nothing of it is to reach the page once it is over, or the next one.
  private over = new AbortController();

  private status: Status;

  constructor(private c: Conversation, private setup: Setup) {
    this.status = new Status((state) => c.setState(state));
  }

  // GPT-Live reached by the page itself (WebRTC). Through the server it is a room's engine, as Nova Sonic is.
  private get steady(): boolean {
    return this.setup.webrtc && !this.setup.inRoom;
  }

  // Who said something, as its line has it. By the name, which is all the room tells of who it was (and which is the
  // same again for one who left and came back): of two by one name, each page takes the other's words for its own.
  private who(name: string | undefined): Pick<Turn, "name" | "theirs"> {
    return { name, theirs: name != null && this.me != null && name !== this.me };
  }

  private said(role: Said["role"], event: Transcript): void {
    const { c } = this;
    const last = this.turns.at(-1);
    // A user's turn in a room is the one the server says it is (by its number), wherever its line is by now: someone
    // else's may have come after it, and more of this one comes still. Otherwise, the last line if it is this side's.
    let turn = role === "user" && event.turn != null
      ? this.turns.findLast((t) => t.role === "user" && t.id === event.turn)
      : last?.role === role && !this.broken ? last : undefined;
    if (!turn) {
      this.broken = false;
      turn = { role, text: "", key: c.addTurn(role), id: event.turn };
      if (role === "assistant") {
        turn.models = this.setup.says;
        // How long after the user's last word the voice began, as the server measured it.
        if (event.wait_ms != null) turn.wait = Math.max(event.wait_ms, 0) / 1000;
        c.patchTurn(turn.key, { models: turn.models, wait: turn.wait });
      }
      this.turns.push(turn);
    }
    if (role === "assistant" && this.opus) {
      this.opus = false;
      turn.models = `${this.setup.says} → opus`;
    }
    if (role === "user" && event.name) turn.name = event.name;
    let other: string | undefined;
    if (role === "user" && turn.only) {
      // Until now only the other recognizer had heard it: its hearing goes below.
      other = `Transcribe: ${turn.only}`;
      turn.text = turn.only = "";
    }
    turn.text += event.delta ?? "";
    c.patchTurn(turn.key, { text: turn.text, models: turn.models, ...this.who(turn.name), ...(other == null ? {} : { other }) });
    if (role === "assistant") c.scene.said(turn.key, turn.text, (turn.models ?? "").includes("opus"));
    else c.scene.heard(turn.key, turn.text, turn.name);
    if (role === "user") this.status.hears();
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
    c.patchTurn(turn.key, { text: turn.text, ...this.who(turn.name), other: event.same || turn.only ? "" : `Transcribe: ${event.text}` });
  }

  // The talk so far, for one who comes into a room where it has been going on: the last few turns,
  // and, if there was more, a summary of it that comes after (room.summary).
  private history(event: Extract<LiveEvent, { type: "room.history" }>): void {
    const { c } = this;
    this.earlier = event.earlier ? c.addTurn("summary", "前の話を要約しています…", { name: "ここまでの話" }) : null;
    for (const past of event.turns) {
      if ("note" in past) this.wrote(past.note);
      else if ("file" in past) this.attached(past.file);
      else {
        this.turns.push({ role: past.role, text: past.text, key: c.addTurn(past.role, past.text, this.who(past.name)), id: past.id, name: past.name });
        this.broken = false; // the last line is of words said again: more of them goes on with it
      }
    }
  }

  // What the expert wrote in the chat, and a file attached: each a line of its own.
  private wrote(text: string): void {
    this.c.addTurn("note", text);
    this.broken = true;
  }

  private attached(file: Attachment): void {
    this.c.addTurn("file", file.name, { file, ...this.who(file.by || undefined) });
    this.broken = true;
  }

  // (The line appears when the room says it, to this page as to the others.)
  write(text: string): boolean {
    const socket = this.live?.socket;
    if (socket?.readyState !== 1) return false;
    socket.send(JSON.stringify({ type: "chat.text", text }));
    return true;
  }

  attach(file: File): void {
    const socket = this.live?.socket;
    if (socket?.readyState !== 1) return this.c.error(`「${file.name}」を添付できませんでした: 会話にまだつながっていません。`);
    const ref = ++this.offered;
    this.offers.set(ref, file);
    this.c.sending(1);
    socket.send(JSON.stringify({ type: "file.offer", ref, name: file.name, mime: file.type, size: file.size }));
  }

  link(id: string): Promise<string> {
    const socket = this.live?.socket;
    if (socket?.readyState !== 1) return Promise.reject(new Error("会話につながっていません。"));
    const ref = ++this.offered;
    return new Promise((resolve, reject) => {
      const late = setTimeout(() => this.links.get(ref)?.(null, "応答がありません。"), 10_000);
      // Answered once: by the room, by the time running out, or by the conversation ending (drop).
      this.links.set(ref, (url, why) => {
        clearTimeout(late);
        this.links.delete(ref);
        if (url) resolve(url);
        else reject(new Error(why ?? "ファイルがありません。"));
      });
      socket.send(JSON.stringify({ type: "file.link", ref, id }));
    });
  }

  // The room says where the file offered goes: sent there, and the room is told it has been.
  private async upload(event: Extract<LiveEvent, { type: "file.upload" }>): Promise<void> {
    const file = this.offers.get(event.ref);
    if (!file) return;
    try {
      const form = new FormData();
      for (const [field, value] of Object.entries(event.fields)) form.append(field, value);
      form.append("file", file);
      const response = await fetch(event.url, { method: "POST", body: form, signal: this.over.signal });
      if (!response.ok) throw new Error(`${response.status}`);
      this.live?.socket?.send(JSON.stringify({ type: "file.sent", ref: event.ref, id: event.id }));
    } catch (error) {
      if (!this.over.signal.aborted) this.c.error(`「${file.name}」を送れませんでした: ${error}`);
    } finally {
      this.done(event.ref);
    }
  }

  private done(ref: number | undefined): File | undefined {
    const file = ref == null ? undefined : this.offers.get(ref);
    if (file && this.offers.delete(ref!)) this.c.sending(-1);
    return file;
  }

  private event(event: LiveEvent): void {
    const { c } = this;
    if (event.type === "room.members") c.members(event, this.me);
    else if (event.type === "room.gate") c.gateNow(event.on);
    else if (event.type === "room.history") this.history(event);
    else if (event.type === "room.summary") {
      if (this.earlier != null) c.patchTurn(this.earlier, { text: event.text || "前の話は要約できませんでした。" });
      this.earlier = null;
    } else if (event.type === "session.input_transcript.other") this.heard(event);
    else if (event.type === "activity") c.activity(event);
    else if (event.type === "chat.note") this.wrote(event.text);
    else if (event.type === "attachment") this.attached(event.file);
    else if (event.type === "file.upload") void this.upload(event);
    else if (event.type === "file.link") {
      this.links.get(event.ref)?.(event.url);
    } else if (event.type === "file.refused") {
      const file = this.done(event.ref);
      c.error(`${file ? `「${file.name}」を` : ""}添付できませんでした: ${event.message}`);
    }
    else if (event.type === "stage.events") { // the page in the frame, the same for everyone
      c.scene.shown(event);
      this.status.asks(event.events.findLast(asking)?.on ?? false);
    } else if (event.type === "stage.event") {
      c.scene.done(event);
      if (asking(event.event)) this.status.asks(event.event.on);
    }
    else if (event.type === "session.input_transcript.delta") this.said("user", event);
    else if (event.type === "session.output_transcript.delta") this.said("assistant", event);
    else if (event.type === "opus") this.opus = true;
    else if (event.type === "session.closed") {
      if (event.usage?.seconds != null) c.setTiming(`利用 ${Math.round(event.usage.seconds)} 秒`);
      this.drop();
    } else if (event.type === "error") {
      this.told = true;
      c.error(`${this.setup.label}: ${event.error?.message ?? JSON.stringify(event)}`);
    } else if (event.type !== "session.started") {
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
    if (line) console.log(line);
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
    const { continuous } = this.setup; // its voice comes as it is to be heard, silence and all
    const device = c.mic;
    const microphone = await openMicrophone(device, () => !this.dropped && c.mic === device && c.micGone());
    if (this.dropped) return microphone.getTracks().forEach((track) => track.stop());
    mute(microphone, c.view.muted); // as chosen while it was being opened
    // Held from here on, so that whatever ends the conversation, or goes wrong on the way into it, lets go of it.
    const session: Session = (this.live = { microphone, device, wanted: device });
    const gone = () => this.live !== session;
    c.micNow(microphone);
    void c.listMics();
    this.setMic(c.mic); // another may have been chosen while this one was being asked for
    const sound = await openSound(microphone);
    if (gone()) return void sound.context.close();
    session.meter = sound.context;
    session.rewire = (next) => {
      sound.use(next);
      session.output?.use(next);
    };
    if (session.microphone !== microphone) sound.use(session.microphone); // or while the sound was being opened
    // (Once the devices are known, and so that the one kept from before is not heard here.)
    void c.listMics().catch(() => {}).then(() => {
      if (gone()) return;
      session.route = () => new CallOutput(sound.context, sound.voice);
      const { output, outputs } = c.view;
      if (outputs.some((one) => one.id === output)) this.setOutput(output);
      else if (output) c.endOutput("デバイスが見つからないため、通話への出力を終えました。");
    });
    // GPT-Live sends its voice as it is to be heard, silence and all; Nova Sonic sends each
    // phrase at once, and says when what is waiting should be thrown away.
    // The others' voices come too: every frame then says first whose it is, and those the person has said not to
    // play here are left out.
    // Sound goes packed (Opus) where the browser can: this page's microphone to the room, which unpacks it for the
    // model and passes it on as it is; and the others' voices to this page. (Found out before the socket is there:
    // once it is, nothing is waited for until it is listened to.)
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
    const unpacks = await canUnpack();
    if (gone()) return;
    const unpackers = new Map<number, Unpacker>(); // whose voice -> what unpacks it
    const socket = await roomSocket(c.room);
    if (gone()) return socket.close(); // let go of while the socket's token was being got
    socket.binaryType = "arraybuffer";
    session.socket = socket;
    this.turns = [];
    c.setState("connecting"); // until the session answers

    // What is waiting to be played: AHEAD seconds are kept ahead so a late chunk leaves no gap,
    // and when more than BEHIND has piled up, silence is skipped until it is caught up.
    const AHEAD = 0.25, BEHIND = 0.8;
    let id = 0, pushed = 0, since = 0, running = false, started = false;
    // The room is told what is played of the voice, a unit at a time.
    const units = new Units((unit, done) => {
      if (socket.readyState === 1) socket.send(JSON.stringify({ type: "played", id: unit, done }));
    });
    sound.onPlayer((event) => {
      if (event.type === "idle") {
        if (event.last !== id - 1) return; // it was said before more was given: the player has that to play
        running = false;
        this.status.plays(false);
      } else if (event.type === "started") units.started(event.id);
      else units.done(event.id);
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
      voices: unpacks ? "opus" : true,
      opus: packer !== null || undefined, // (as it is now: one that failed before this is said never packed)
      backchannel: this.setup.nods ? settings.backchannel : undefined,
    } satisfies LiveStart));
    socket.onmessage = ({ data }) => this.read(() => {
      if (typeof data === "string") {
        const event: LiveEvent = JSON.parse(data);
        if (event.type === "session.started") {
          this.me = event.name ?? null;
          c.am(event.id);
          if (event.gate != null) c.gateNow(event.gate); // the room's, which one who came in later did not choose
          started = true;
          clearTimeout(session.deadline);
          if (c.view.muted) this.setMuted(true); // muted while the session was being begun: it is told now
          this.status.begin();
        } else if (event.type === "clear") {
          running = false;
          this.status.cut();
          units.forget();
          c.scene.hush();
          return sound.play({ type: "clear" });
        } else if (event.type === "pause" || event.type === "resume") {
          this.status.holds(event.type === "pause");
          return sound.play({ type: event.type });
        } else if (event.type === "voice.unit") {
          return event.end ? units.ended(event.id) : units.begins(event.id);
        }
        return this.event(event);
      }
      const from = new Uint8Array(data, 0, 1)[0] ?? 0;
      if (from) {
        if (c.hushes(from)) return;
        // Somebody in the room: heard as it comes, whatever the model is saying.
        if (new Uint8Array(data, 1, 1)[0] === 0) return sound.hear(from, toFloat(new Int16Array(data.slice(2))).samples);
        let unpacker = unpackers.get(from);
        if (!unpacker) {
          unpackers.set(from, (unpacker = new Unpacker((samples) => sound.hear(from, samples))));
          codecs.push(unpacker);
        }
        return unpacker.unpack(data.slice(2));
      }
      const { samples, peak } = toFloat(new Int16Array(data.slice(1)));
      if (!running) {
        running = true;
        pushed = AHEAD * 24000;
        since = sound.context.currentTime;
        sound.play({ type: "push", id: id++, samples: new Float32Array(pushed) });
      }
      const waiting = pushed / 24000 - (sound.context.currentTime - since);
      if (continuous && waiting > BEHIND && peak < SILENT) return;
      if (waiting > MOST) {
        running = false;
        this.status.cut();
        units.drop();
        sound.play({ type: "clear" });
        return; // this piece with the rest: the next begins afresh
      }
      pushed += samples.length;
      units.given(id);
      sound.play({ type: "push", id: id++, samples });
      if (!continuous) this.status.plays(true);
      else if (peak >= SILENT) this.status.sounds(waiting * 1000);
    });
    socket.onclose = () => {
      if (this.live === session) this.closed(started);
    };
    sound.onFrame(({ pcm, peak }) => {
      c.onLevel(peak);
      // Muted, the room is sent nothing (it has been told, and waits for nothing).
      if (!started || socket.readyState !== 1 || c.view.muted) return;
      if (packer) packer.pack(pcm);
      else socket.send(pcm);
    });
  }

  // GPT-Live over WebRTC: the browser carries the voice both ways, and plays it itself. The conversation is the
  // room's all the same: the offer goes to it, the model's answer comes back from it, and so does all that is said.
  private async startPeer(): Promise<void> {
    const { c } = this;
    const { settings } = c.view;
    const device = c.mic;
    const microphone = await openMicrophone(device, () => !this.dropped && c.mic === device && c.micGone());
    if (this.dropped) return microphone.getTracks().forEach((track) => track.stop());
    mute(microphone, c.view.muted);
    // Held from here on, each thing as it is got, so that whatever goes wrong on the way lets go of what there is.
    const session: Session = (this.live = { microphone, device, wanted: device });
    c.micNow(microphone);
    void c.listMics();
    const peer = (session.peer = new RTCPeerConnection());
    const audio = (session.audio = new Audio());
    audio.autoplay = true;
    this.turns = [];
    c.setState("connecting"); // until the session answers
    let voice: AnalyserNode | null = null; // how loud the model's voice is, which the browser plays by itself
    peer.ontrack = (event) => {
      audio.srcObject = new MediaStream([event.track]);
      audio.play().catch(() => c.error("音声を再生できません。ページをクリックしてからもう一度始めてください。"));
      voice = meter.createAnalyser();
      meter.createMediaStreamSource(audio.srcObject).connect(voice);
    };
    const senders = microphone.getAudioTracks().map((track) => peer.addTrack(track, microphone));
    // The connection itself says when nothing gets through any more (the network changed, or went).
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
    let source = meter.createMediaStreamSource(microphone);
    source.connect(analyser);
    session.rewire = async (next) => {
      await senders[0]?.replaceTrack(next.getAudioTracks()[0] ?? null);
      source.disconnect();
      source = meter.createMediaStreamSource(next);
      source.connect(analyser);
    };
    if (c.mic !== device) this.setMic(c.mic); // another was chosen while the first was being asked for
    const samples = new Float32Array(analyser.fftSize);
    const loudest = (of: AnalyserNode) => {
      of.getFloatTimeDomainData(samples);
      return samples.reduce((max, s) => Math.max(max, Math.abs(s)), 0);
    };
    session.frame = setInterval(() => {
      c.onLevel(loudest(analyser));
      if (voice && loudest(voice) >= SILENT) this.status.sounds();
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

    const socket = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws?room=${c.room}`);
    session.socket = socket;
    let started = false;
    session.deadline = setTimeout(() => {
      if (this.live !== session || started) return;
      c.error("会話を始められませんでした（サーバーが答えません）。");
      this.drop();
    }, STARTED);
    socket.onopen = () => socket.send(JSON.stringify({
      type: "start", persona: settings.persona, voice: settings.speaker, room: c.room, sdp: peer.localDescription!.sdp,
    } satisfies LiveStart));
    socket.onmessage = ({ data }) => this.read(() => {
      if (typeof data !== "string") return; // (no voice comes this way)
      const event: LiveEvent = JSON.parse(data);
      if (event.type !== "session.started") return this.event(event);
      started = true;
      clearTimeout(session.deadline);
      // A room that was begun otherwise has no answer for this page's offer.
      if (!event.sdp) throw new Error("この部屋には WebRTC では入れません");
      if (c.view.muted) this.setMuted(true); // muted while the session was being begun: it is told now
      peer.setRemoteDescription({ type: "answer", sdp: event.sdp }).then(
        () => this.live === session && this.status.begin(),
        (error) => {
          if (this.live !== session) return;
          c.error(`GPT-Live に接続できません: ${error}`);
          this.drop();
        },
      );
    });
    socket.onclose = () => {
      if (this.live === session) this.closed(started);
    };
  }

  // The way to the room has closed: told, unless the person is ending the conversation. Once it has begun, that is
  // told whatever else the server has complained of before.
  private closed(started: boolean): void {
    if (this.closing) return this.drop();
    if (started) this.c.error("サーバーとの接続が切れました。もう一度入り直してください。");
    else if (!this.told) this.c.error("会話を始められませんでした（接続が閉じました）。"); // (unless the server said why)
    this.drop();
  }

  // Another microphone, the conversation going on: opened beside the one there is, put in its place, and that one
  // let go of. One at a time: of several asked for meanwhile, the last is the next. One that cannot be opened or put
  // in place leaves the conversation with the one it had, which is the one shown as chosen again.
  setMic(device: string): void {
    const session = this.live;
    if (!session) return; // (before there is a session: it sees to it once there is)
    session.wanted = device;
    if (session.switching) return;
    session.switching = true;
    void this.switch(session).finally(() => (session.switching = false));
  }

  private async switch(session: Session): Promise<void> {
    const { c } = this;
    const stop = (microphone: MediaStream) => microphone.getTracks().forEach((track) => track.stop());
    while (this.live === session && session.wanted !== session.device) {
      const device = session.wanted;
      const meant = () => this.live === session && session.wanted === device;
      try {
        const next = await openMicrophone(device); // that one, or none: the conversation has one that works
        if (!meant()) {
          stop(next);
          continue;
        }
        // Both are the session's until the one takes the other's place: muted together, and let go of together.
        session.coming = next;
        mute(next, c.view.muted);
        if (session.rewire) await session.rewire(next); // (not there yet: put in place as the sound is opened, with no wait here)
        if (this.live !== session) return; // (let go of, both, by what ended it)
        stop(session.microphone);
        session.microphone = next;
        session.coming = undefined;
        session.device = device;
        c.micNow(next);
        void c.listMics();
      } catch (error) {
        if (session.coming) stop(session.coming);
        session.coming = undefined;
        if (!meant()) continue;
        session.wanted = session.device;
        c.micKept(session.device);
        c.error(`マイクを切り替えられませんでした: ${error instanceof Error ? error.message : error}`);
      }
    }
  }

  setOutput(device: string): void {
    const session = this.live;
    if (!session?.route || this.closing) return; // (before there is a sound: it is seen to once there is)
    session.output?.stop();
    session.output = undefined;
    if (!device) return;
    const output = (session.output = session.route());
    output.start(device, session.microphone).catch((error) => {
      if (session.output !== output) return; // another by now, or none
      this.c.endOutput(`通話への出力を始められません: ${error instanceof Error ? error.message : error}`);
    });
  }

  setMuted(on: boolean): void {
    mute(this.live?.microphone, on);
    mute(this.live?.coming, on);
    if (this.live?.socket?.readyState === 1) this.live.socket.send(JSON.stringify({ type: "session.mute", on }));
  }

  setGate(on: boolean): void {
    if (this.live?.socket?.readyState === 1) this.live.socket.send(JSON.stringify({ type: "session.gate", on }));
  }

  /** Ask the session to end, so its usage is reported; then let go of everything. */
  stop(): void {
    const { live } = this;
    if (!live) return this.drop();
    live.output?.stop(); // at once: the rest may wait for the other side's last word
    live.output = undefined;
    if (live.peer) this.stats(live.peer).catch(() => {});
    if (live.socket?.readyState === 1 && !this.closing) {
      live.socket.send(JSON.stringify({ type: "session.close" }));
      this.closing = setTimeout(() => this.drop(), 3000);
    } else {
      this.drop();
    }
  }

  private release(): void {
    const ended = this.live;
    this.live = null;
    if (!ended) return;
    clearInterval(ended.frame);
    clearInterval(ended.stats);
    clearTimeout(ended.deadline);
    ended.output?.stop();
    ended.output = undefined;
    void ended.meter?.close();
    ended.codecs?.forEach((codec) => codec.close());
    ended.microphone.getTracks().forEach((track) => track.stop());
    ended.coming?.getTracks().forEach((track) => track.stop());
    if (ended.socket) ended.socket.onclose = ended.socket.onmessage = null;
    ended.socket?.close();
    ended.peer?.close();
    if (ended.audio) ended.audio.srcObject = null;
  }

  drop(): void {
    if (this.dropped) return;
    this.dropped = true;
    this.over.abort();
    clearTimeout(this.closing);
    this.status.end();
    for (const answer of [...this.links.values()]) answer(null, "会話が終わりました。");
    this.release();
    this.c.left(this);
  }
}
