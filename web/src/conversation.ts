// The page's own state, apart from how it is drawn: what the server offers, what the person has chosen, and the
// conversation as it goes (what was said, who is in the room, what goes on behind the voice). The engines write to
// it; the components draw what it holds.

import { ALIASES, type Input, isLoop, isSame } from "./audio";
import { directLogout, directReady, directSpeakers, onSignIn } from "./direct";
import type { Engine } from "./engines/engine";
import { Live } from "./engines/live";
import { Extra } from "./extra";
import { canRoute } from "./output";
import type { ActivityEvent, Attachment, Present, Roster, Speakers } from "./protocol";
import { Stage } from "./stage";
import { Store } from "./store";

export type StateName = "off" | "connecting" | "idle" | "hearing" | "thinking" | "speaking";

/** A line of the log. */
export interface Turn {
  key: number;
  /** "note": what the expert wrote in the chat (Markdown). "file": a file attached (`file`). */
  kind: "user" | "assistant" | "summary" | "error" | "note" | "file";
  text: string;
  file?: Attachment;
  /** Who said it, with several in the room; or what a summary is of. */
  name?: string;
  /** Somebody else's in the room, and not this page's own. */
  theirs?: boolean;
  /** Which models wrote it ("haiku → opus"), over an answer. */
  models?: string;
  /** Seconds between the last word heard and the first said. */
  wait?: number;
  /** A second recognizer's hearing of it, where the two differ. */
  other?: string;
}

/** Something going on behind the voice. */
export interface Doing {
  id: number;
  at: string;
  text: string;
  busy: boolean;
  took: string;
}

export interface Settings {
  persona: string;
  speaker: string;
  mic: string;
  backchannel: boolean;
  gate: boolean;
  transport: "ws" | "webrtc";
  name: string;
}

/** What the server is, as it answered when the page opened. */
export interface Setup extends Pick<Speakers, "engine" | "label" | "says" | "nods" | "webrtc" | "continuous" | "files"> {
  speakers: { id: string; name: string }[];
  /** The name the model answers to in a meeting, where there can be one. */
  gate: string | null;
  signed: string;
  /** Through the server (every engine but one reached over WebRTC): a room, which others may come into. */
  inRoom: boolean;
}

export interface View {
  setup: Setup | null;
  /** The server did not answer: there is nothing to start. */
  failed: boolean;
  /** Set while the person is asked to sign in: what to do with what they type. */
  signIn: ((user: string, password: string) => Promise<void>) | null;
  inCall: boolean;
  /** In a conversation: the microphone is heard by nobody (a conversation begins with it heard). */
  muted: boolean;
  state: StateName;
  timing: string;
  notice: string;
  turns: Turn[];
  /** Back in the lobby, with the conversation just ended to look at. */
  past: boolean;
  doings: Doing[];
  members: string[];
  /** Whose microphones are muted, as the room says (this page's own: `muted`). */
  mutes: string[];
  /** In the order of `members`: who each one is, and the number their voice comes marked with for now (0: it is not passed on). */
  ids: string[];
  voices: number[];
  /** Whose voices are not played here, as the person chose in the conversation, one by one. */
  hushed: string[];
  /** The second input this page brings into the room ("": none; else as `openExtra` takes it), and which of `ids` are
   *  its own such, in this conversation (those that are over too: some of what they sent may still be on its way back). */
  extra: string;
  /** It is heard by nobody, apart from whether the microphone is (one begins heard). */
  extraMuted: boolean;
  extras: string[];
  /** Which of `ids` this page is. */
  mine: string | null;
  floor: string | null;
  me: string | null;
  mics: Input[];
  /** What can be played into, and which of it a call in another app takes for its microphone ("": none): it is given
   *  the voice and this page's microphone. Kept for the next conversation. */
  outputs: Input[];
  output: string;
  /** In a conversation: the name of the microphone it is heard through, as the browser gives it. */
  using: string;
  /** And which input that is. */
  used: Pick<Input, "id" | "group">;
  /** A conversation is going on in the room, and whether it is a meeting is the room's: not to be chosen from outside. */
  held: boolean;
  /** How many files this page is sending to the conversation just now. */
  sending: number;
  settings: Settings;
}

export class Conversation {
  // The room, which others join by the same address (?room=...). A new one if the address names none.
  // Chosen as the page opens, so that asking for the voices can wake the room's container on the Runtime.
  readonly room = (new URLSearchParams(location.search).get("room") || "").replace(/[^A-Za-z0-9_-]/g, "").slice(0, 64)
    || Array.from(crypto.getRandomValues(new Uint8Array(9)), (b) => (b % 36).toString(36)).join("");
  readonly scene = new Stage();
  readonly store = new Store<View>({
    setup: null, failed: false, signIn: null, inCall: false, muted: false, state: "off", timing: "", notice: "",
    turns: [], past: false, doings: [], members: [], mutes: [], ids: [], voices: [], hushed: [], extra: "", extraMuted: false, extras: [], mine: null, floor: null, me: null, mics: [], outputs: [], output: localStorage.output ?? "", using: "", used: { id: "", group: "" }, held: false, sending: 0,
    settings: {
      persona: "", speaker: "", mic: localStorage.mic ?? "", backchannel: localStorage.backchannel !== "0", gate: false,
      transport: localStorage.transport === "webrtc" ? "webrtc" : "ws", name: "",
    },
  });
  /** How loud the microphone is, to whoever draws it: told at every frame, so not through the store. */
  onLevel: (peak: number) => void = () => {};

  private engine: Engine | null = null;
  private extra: Extra | null = null;
  private keys = 0;
  private doing = new Map<string, { id: number; began: number }>(); // what takes a while, and since when
  private tick: ReturnType<typeof setInterval> | null = null;
  private probing = false;

  get view(): View {
    return this.store.get();
  }

  // Each speech engine has its own voices, and a person to go with them: kept apart by the engine's name.
  private key(name: string): string {
    const engine = this.view.setup?.engine ?? "voicevox";
    return engine === "voicevox" ? name : `${name}.${engine}`;
  }

  // --- Before a conversation

  /** As the page opens: what the server offers, who is in the room, and the microphones. */
  async open(): Promise<void> {
    onSignIn((submit) => {
      this.store.set({
        signIn: async (user, password) => {
          await submit(user, password);
          this.store.set({ signIn: null });
        },
      });
    });
    if (navigator.mediaDevices) navigator.mediaDevices.ondevicechange = () => void this.listMics();
    void this.listMics();
    try {
      await this.load();
    } catch (error) {
      this.store.set({ failed: true });
      this.error(`声の一覧を取得できません: ${error}`);
    }
  }

  // What the server (or the room's container on the Runtime) answers: its voices, and for a room who is in it.
  private async ask(): Promise<Speakers> {
    const direct = await directReady; // straight to the Runtime (direct.ts), or this page's own server
    if (direct) return directSpeakers(direct, this.room);
    const response = await fetch(`api/speakers?room=${this.room}`);
    if (!response.ok) throw new Error(`api/speakers ${response.status}`);
    return response.json();
  }

  private async load(): Promise<void> {
    const { speakers, default: fallback, engine, label, says, nods, webrtc, continuous, persona, gate, room: present, signed, files } = await this.ask();
    // Every engine is a room's, through the server; but one the page reaches by itself, over WebRTC.
    const inRoom = !(webrtc && this.view.settings.transport === "webrtc");
    // Which engine this page talks to, where it cannot be missed: several may be open side by side.
    document.title = `${label} · Duplex Voice`;
    const setup: Setup = {
      engine, label, says, nods, webrtc, continuous, speakers: speakers.map((s) => ({ id: String(s.id), name: s.name })), gate: gate?.name ?? null,
      signed: signed ?? "", inRoom, files,
    };
    this.store.set({ setup });
    const chosen = localStorage[this.key("speaker")] ?? String(fallback);
    this.store.set({
      settings: {
        ...this.view.settings,
        persona: localStorage[this.key("persona")] ?? persona,
        speaker: setup.speakers.some((s) => s.id === chosen) ? chosen : String(fallback),
        name: signed ? "" : localStorage.name ?? "",
      },
    });
    // A meeting or a talk with one person: the server says whether it can be either, and how it would begin.
    // A conversation already going on in the room is what it is: the choice is the first one's who came in.
    if (gate) this.gateNow(present.gate ?? (localStorage.gate == null ? gate.on : localStorage.gate === "1"));
    this.store.set({ held: present.gate != null });
    if (inRoom) {
      // The address says the room from now on: a reload, or the link passed on, comes back to it.
      const params = new URLSearchParams(location.search);
      if (params.get("room") !== this.room) {
        params.set("room", this.room);
        history.replaceState(null, "", `${location.pathname}?${params}`);
      }
      this.members(present);
      // Looked at again after a while: who is in the room, and whether it is a meeting, may have changed meanwhile.
      const again = () => void (!document.hidden && !this.view.inCall && this.look());
      document.addEventListener("visibilitychange", again);
      window.addEventListener("focus", again);
    }
  }

  // The room is asked again who is in it now.
  private async look(): Promise<void> {
    try {
      const { room: present } = await this.ask();
      if (this.view.inCall) return;
      this.members(present);
      this.store.set({ held: present.gate != null });
      if (present.gate != null) this.gateNow(present.gate);
      else if (this.view.setup?.gate && localStorage.gate != null) this.gateNow(localStorage.gate === "1"); // nobody's now: one's own choice again
    } catch {} // what was shown stays
  }

  /** What the person chooses in the lobby, kept for the next time the page is opened. (The microphone is chosen
   *  in a conversation too, which goes on with the one chosen.) */
  choose(patch: Partial<Settings>): void {
    // Whether a room in conversation is a meeting is the room's, as long as one is outside it: changed from inside,
    // where everyone is told.
    if (this.view.held && !this.view.inCall) patch = { ...patch, gate: undefined };
    const transport = patch.transport != null && patch.transport !== this.view.settings.transport;
    this.store.set({ settings: { ...this.view.settings, ...patch, gate: patch.gate ?? this.view.settings.gate } });
    if (patch.mic != null) {
      localStorage.mic = patch.mic;
      this.engine?.setMic(this.mic);
    }
    if (patch.speaker != null) localStorage[this.key("speaker")] = patch.speaker;
    if (patch.persona != null) localStorage[this.key("persona")] = patch.persona;
    if (patch.backchannel != null) localStorage.backchannel = patch.backchannel ? "1" : "0";
    if (patch.transport != null) localStorage.transport = patch.transport;
    // Whether the page is in a room goes with the transport (GPT-Live): it is set up again, as it is when it is opened.
    if (transport && this.view.setup?.webrtc) location.reload();
    if (patch.name != null) localStorage.name = patch.name.trim();
    if (patch.gate != null) {
      localStorage.gate = patch.gate ? "1" : "0";
      this.engine?.setGate?.(patch.gate); // the meeting mode changes at once, in the conversation too
    }
  }

  /** How the room is, as its server says: shown, and neither kept as this person's choice nor sent back. */
  gateNow(on: boolean): void {
    if (on !== this.view.settings.gate) this.store.set({ settings: { ...this.view.settings, gate: on } });
  }

  /** The microphone the conversation will use: the one chosen, unless the list shows it is not there any more.
   *  (Before the page may use a microphone a browser lists none by name: the one chosen is then asked for as it is.) */
  get mic(): string {
    const { mics, settings } = this.view;
    return !mics.length || mics.some((mic) => mic.id === settings.mic) ? settings.mic : "";
  }

  /** The microphone chosen was asked for and is not there: the conversation goes on with the browser's own. */
  micGone = (): void => {
    this.addTurn("error", "選んでいたマイクが見つからないため、既定のマイクを使います。");
  };

  /** The microphone the conversation is heard through from here on: its name is shown where it is chosen. */
  micNow(microphone: MediaStream): void {
    const track = microphone.getAudioTracks()[0];
    const { deviceId: id = "", groupId: group = "" } = track?.getSettings() ?? {};
    this.store.set({ using: track?.label ?? "", used: { id, group } });
    this.apart();
  }

  /** The second input is heard by nobody until it is unmuted. The microphone is as it was. */
  muteExtra(on: boolean): void {
    if (!this.extra) return;
    this.store.set({ extraMuted: on });
    this.extra.setMuted(on);
  }

  // One input is not both the microphone and the second one: muted as the one, it would still be heard as the other.
  // And what a call is given is not heard here again, as the microphone or as the second one.
  // (`listed`: the devices have just been listed, so that one missing is gone.)
  private apart(listed = false): void {
    const { extra, mics, used } = this.view;
    if (extra && (extra === used.id || mics.some((mic) => mic.id === extra && isSame(mic, used)))) {
      this.extra?.stop("マイクに使っているため、追加の入力を終えました。");
    }
    const { output, outputs } = this.view;
    if (!this.engine || this.view.setup?.inRoom === false || !output || !used.id) return; // (none is given outside a room)
    const given = outputs.find((one) => one.id === output);
    if (!given) {
      if (listed) this.endOutput("デバイスが見つからないため、通話への出力を終えました。");
    } else if (isLoop(given, outputs.find((one) => one.id === "default"))) { // (the person would hear themselves)
      this.endOutput("既定の出力と同じデバイスのため、通話への出力を終えました。");
    } else if (isLoop(given, used) || isLoop(given, mics.find((mic) => mic.id === this.view.extra))) {
      this.endOutput("同じデバイスを入力に使っているため、通話への出力を終えました。");
    }
  }

  /** A call in another app is given the voice and the microphone through this device from here on ("": none is). */
  setOutput(device: string): void {
    this.store.set({ output: device });
    localStorage.output = device;
    this.engine?.setOutput?.(device);
  }

  /** It cannot be given them any more. */
  endOutput(why: string): void {
    this.setOutput("");
    this.error(why);
  }

  /** The conversation could not go over to the microphone chosen: the one it has is the one chosen again. */
  micKept(device: string): void {
    this.store.set({ settings: { ...this.view.settings, mic: device } });
    localStorage.mic = device;
  }

  async listMics(): Promise<void> {
    const devices = (await navigator.mediaDevices?.enumerateDevices()) ?? [];
    const named = (kind: MediaDeviceKind): Input[] =>
      devices.filter((d) => d.kind === kind && d.label).map((d) => ({ id: d.deviceId, label: d.label, group: d.groupId }));
    this.store.set({ mics: named("audioinput"), outputs: canRoute() ? named("audiooutput") : [] });
    // A microphone known by an alias is the one the system now uses, which may be another than when it was opened.
    const { mics, used } = this.view;
    const now = ALIASES.includes(used.id) && mics.find((mic) => mic.id === used.id);
    if (now) this.store.set({ used: { id: used.id, group: now.group } });
    this.apart(!devices.length || devices.some((d) => d.label)); // (before the page may use a microphone, they come without names)
  }

  /** A browser names the microphones only once the page may use one: asked when the list is first reached for. */
  async probeMics(): Promise<void> {
    if (this.view.mics.length || this.engine || this.probing) return;
    this.probing = true;
    try {
      const probe = await navigator.mediaDevices.getUserMedia({ audio: true });
      probe.getTracks().forEach((track) => track.stop());
      await this.listMics();
    } catch {
      this.error("マイクの使用が許可されていないため、マイクの一覧を出せません。");
    } finally {
      this.probing = false;
    }
  }

  async logout(): Promise<void> {
    await directLogout(await directReady.catch(() => null));
  }

  // --- Into a conversation, and out of it

  /** Into the conversation: the log starts afresh (a room sends what was said before this page came in). */
  enter(): void {
    const { setup } = this.view;
    if (this.engine || !setup) return;
    this.store.set({
      notice: "", timing: "", turns: [], past: false, doings: [], inCall: true, muted: false, sending: 0, using: "", used: { id: "", group: "" }, extras: [],
      ...(setup.inRoom ? { members: [], mutes: [], ids: [], voices: [], hushed: [], mine: null, floor: null, me: null } : {}),
    });
    this.scene.start();
    const engine = (this.engine = new Live(this, setup));
    engine.start().catch((error) => {
      // A beginning given up because the conversation was ended meanwhile is not a problem to tell: least of all
      // in the next conversation, should there be one by now.
      if (this.engine !== engine) return;
      engine.drop();
      this.error(error?.name === "NotAllowedError" ? "マイクの使用が許可されていません。" : String(error));
    });
  }

  /** The microphone is heard by nobody, the model included, until it is unmuted: nothing of it leaves the page,
   *  and a room is told so (it waits for nothing from this page meanwhile, and shows the others). */
  mute(on: boolean): void {
    this.store.set({ muted: on });
    this.engine?.setMuted(on);
  }

  /** What is heard beside the microphone from here on ("": nothing), in place of what was. */
  setExtra(source: string): void {
    this.extra?.stop();
    if (!source || !this.engine) return;
    const extra = (this.extra = new Extra(this.room, source, {
      began: (id) => this.store.set({ extras: [...this.view.extras, id] }),
      ended: (why) => {
        this.extra = null;
        this.store.set({ extra: "" });
        if (why) this.error(why);
      },
    }));
    this.store.set({ extra: source, extraMuted: false });
    void extra.start();
    this.apart();
  }

  /** The person writes to the voice, which answers aloud. Whether it was sent. */
  write(text: string): boolean {
    if (this.engine?.write(text)) return true;
    this.error("送れませんでした: 会話にまだつながっていません。");
    return false;
  }

  /** The person attaches files to the conversation. */
  attach(files: Iterable<File>): void {
    for (const file of files) this.engine?.attach?.(file);
  }

  /** Where a file of the conversation is read, as of now. Rejects where that cannot be asked, or is not answered;
   *  with `name` (the person is opening the file), that is said in the log too. */
  link = (id: string, name?: string): Promise<string> =>
    (this.engine?.link?.(id) ?? Promise.reject(new Error("会話につながっていません。"))).catch((why) => {
      if (name != null) this.error(`「${name}」を開けませんでした: ${why instanceof Error ? why.message : why}`);
      throw why;
    });

  /** One more file is being sent (1), or one fewer (-1). */
  sending(by: 1 | -1): void {
    this.store.set({ sending: Math.max(0, this.view.sending + by) });
  }

  /** The person ends the conversation. */
  end(): void {
    this.extra?.stop();
    this.engine?.stop();
  }

  /** An engine has let go of everything: back to the lobby, with what was said kept under the card. */
  left(engine: Engine): void {
    if (this.engine !== engine) return;
    this.engine = null;
    this.extra?.stop();
    this.doing.clear(); // nothing goes on once the conversation is over
    this.store.set({ doings: this.view.doings.map((doing) => (doing.busy ? { ...doing, busy: false } : doing)) });
    this.ticking();
    this.onLevel(0);
    this.scene.stop();
    // Ended on a problem (the session could not begin, the connection broke): said on the lobby's card too,
    // the log being below it.
    const last = this.view.turns.at(-1);
    this.store.set({ state: "off", inCall: false, sending: 0, past: this.view.turns.length > 0, notice: last?.kind === "error" ? last.text : "" });
    if (this.view.setup?.inRoom) void this.look();
  }

  // --- What the engines tell

  setState(state: StateName): void {
    if (state !== this.view.state) this.store.set({ state });
  }

  setTiming(timing: string): void {
    this.store.set({ timing });
  }

  addTurn(kind: Turn["kind"], text = "", more: Partial<Turn> = {}): number {
    const key = ++this.keys;
    this.store.set({ turns: [...this.view.turns, { key, kind, text, ...more }] });
    return key;
  }

  patchTurn(key: number, patch: Partial<Turn>): void {
    this.store.set({ turns: this.view.turns.map((turn) => (turn.key === key ? { ...turn, ...patch } : turn)) });
  }

  /** A problem, told in the log; and before a conversation on the lobby's card, the log not being in sight there. */
  error(text: string): void {
    if (!this.view.inCall) this.store.set({ notice: text });
    this.addTurn("error", text);
  }

  /** Who is in the room; `me`: what the room calls this page. */
  members(present: Present | Roster, me: string | null = null): void {
    const { members, floor, muted } = present;
    const { ids, voices }: Pick<Roster, "ids" | "voices"> = "ids" in present ? present : { ids: [], voices: [] }; // (before the conversation: names only)
    // One who has gone is forgotten: the number their voice was marked with is the next one's.
    this.store.set({ members, floor, me, mutes: muted ?? [], ids, voices, hushed: this.view.hushed.filter((id) => ids.includes(id)) });
  }

  /** Which of the room's people this page is, as the room says once it is let in. */
  am(mine: string): void {
    this.store.set({ mine });
  }

  /** The voice of `id` is not played here from now on (`on`), or is again. */
  hush(id: string, on: boolean): void {
    this.store.set({ hushed: on ? [...new Set([...this.view.hushed, id])] : this.view.hushed.filter((one) => one !== id) });
  }

  /** Whether the voice that comes marked `number` is left out here: as the person chose; or a second input of this
   *  page's own, which they hear where it comes from. */
  hushes(number: number): boolean {
    const id = this.view.ids[this.view.voices.indexOf(number)];
    return id != null && (this.view.extras.includes(id) || this.view.hushed.includes(id));
  }

  // What goes on behind the voice (a question to opus, a search, a summary, a new connection), as the server tells it:
  // a line each, and for what takes a while, how long it has been taking, so that waiting can be told from being stuck.
  activity({ text, key, done }: ActivityEvent): void {
    let doings = this.view.doings;
    let doing = key ? this.doing.get(key) : undefined;
    if (!doing) {
      doing = { id: ++this.keys, began: performance.now() };
      doings = [...doings, { id: doing.id, at: new Date().toLocaleTimeString("ja-JP", { hour12: false }), text, busy: false, took: "" }].slice(-200);
      if (key && !done) this.doing.set(key, doing);
    }
    const { id, began } = doing;
    const took = key && done ? `${((performance.now() - began) / 1000).toFixed(1)} 秒` : undefined;
    this.store.set({
      doings: doings.map((one) => (one.id === id ? { ...one, text, busy: Boolean(key) && !done, ...(took ? { took } : {}) } : one)),
    });
    if (key && done) this.doing.delete(key);
    this.ticking();
  }

  private ticking = (): void => {
    const going = new Map([...this.doing.values()].map(({ id, began }) => [id, `${((performance.now() - began) / 1000).toFixed(1)} 秒…`]));
    const doings = this.view.doings.map((doing) => (going.has(doing.id) ? { ...doing, took: going.get(doing.id)! } : doing));
    this.store.set({ doings });
    if (this.doing.size && !this.tick) this.tick = setInterval(this.ticking, 100);
    else if (!this.doing.size && this.tick) {
      clearInterval(this.tick);
      this.tick = null;
    }
  };
}
