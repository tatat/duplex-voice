// The first pipeline (conversation.py): the server recognizes what the microphone hears, has Claude answer, and
// sends the answer back as a voice, a phrase at a time. The page plays it, and says what it has played.

import { mute, openMicrophone, openSound, type PlayerEvent, type Sound } from "../audio";
import type { Conversation } from "../conversation";
import type { PipelineMessage, PipelineState, Unit } from "../protocol";
import type { Engine } from "./engine";

export class Pipeline implements Engine {
  private microphone: MediaStream | null = null;
  private sound: Sound | null = null;
  private ws: WebSocket | null = null;
  private dropped = false;
  private serverState: PipelineState = "idle";
  private playing = false;
  private units = new Map<number, Unit>(); // what is waiting to be played, by id
  private userTurn: number | null = null;
  private assistant: { key: number; text: string; models: string[] } | null = null;
  private lastTiming: { wait: number; asr: number } | null = null;

  constructor(private c: Conversation) {}

  private show(): void {
    const { ws } = this;
    this.c.setState(!ws ? "off" : ws.readyState === 0 ? "connecting" : this.playing ? "speaking" : this.serverState);
  }

  async start(): Promise<void> {
    const { c } = this;
    const microphone = (this.microphone = await openMicrophone(c.mic, c.micGone));
    if (this.dropped) return this.release();
    mute(microphone, c.view.muted); // as chosen while it was being opened
    void c.listMics();
    const sound = (this.sound = await openSound(microphone));
    if (this.dropped) return this.release();
    sound.onPlayer((event) => this.onPlayer(event));

    const ws = (this.ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`));
    ws.binaryType = "arraybuffer";
    ws.onopen = () => {
      const { persona, speaker, backchannel } = c.view.settings;
      ws.send(JSON.stringify({ type: "start", persona, speaker: Number(speaker), backchannel }));
      this.show();
      sound.onFrame(({ pcm, peak }) => {
        c.onLevel(peak);
        if (this.ws?.readyState === 1) this.ws.send(pcm);
      });
    };
    ws.onmessage = ({ data }) => {
      try {
        if (typeof data === "string") this.onJSON(JSON.parse(data));
        else this.onAudio(data);
      } catch (error) {
        // What cannot be read leaves the conversation in no state to go on from.
        c.error(`サーバーからのメッセージを読めません: ${error}`);
        this.drop();
      }
    };
    let opened = false;
    ws.addEventListener("open", () => (opened = true));
    ws.onclose = () => {
      if (!opened && !this.dropped) c.error("サーバーに接続できませんでした。");
      this.drop();
    };
    this.serverState = "idle";
    this.show();
  }

  private onJSON(message: PipelineMessage): void {
    const { c } = this;
    if (message.type === "state") {
      this.serverState = message.state;
    } else if (message.type === "user") {
      if (!message.text) {
        if (this.userTurn != null) c.removeTurn(this.userTurn); // still tentative: nothing came of it
        this.userTurn = null;
      } else {
        this.userTurn ??= c.addTurn("user", "", { tentative: true });
        c.patchTurn(this.userTurn, { text: message.text, tentative: !message.final });
        c.scene.heard(this.userTurn, message.text);
        if (message.final) this.userTurn = null;
      }
    } else if (message.type === "assistant_start") {
      this.assistant = null;
      this.lastTiming = null;
    } else if (message.type === "assistant_end") {
      // The server says when a reply is all there. The player having nothing left does not: it runs dry between
      // two phrases, after a filler, and when it is cleared for the next reply.
      if (this.serverState === "thinking") this.serverState = "idle";
    } else if (message.type === "timing") {
      this.lastTiming = message;
      c.setTiming(`待ち ${message.wait.toFixed(1)} 秒（認識 ${message.asr.toFixed(1)} 秒）`);
    } else if (message.type === "pause" || message.type === "resume" || message.type === "clear") {
      this.sound?.play({ type: message.type });
      if (message.type === "clear") {
        this.units.clear();
        c.scene.hush();
      }
    } else if (message.type === "character.state") {
      void c.scene.state(message);
    } else if (message.type === "error") {
      c.error(message.message);
      this.serverState = "idle";
    }
    this.show();
  }

  // A frame of the voice: how long its head is, the head (JSON), then the samples.
  private onAudio(buffer: ArrayBuffer): void {
    const length = new DataView(buffer).getUint32(0, true);
    const head: Unit = JSON.parse(new TextDecoder().decode(new Uint8Array(buffer, 4, length)));
    const pcm = new Int16Array(buffer.slice(4 + length));
    const samples = new Float32Array(pcm.length);
    for (let i = 0; i < pcm.length; i++) samples[i] = pcm[i]! / 32768;
    this.units.set(head.id, head);
    this.sound?.play({ type: "push", id: head.id, samples });
  }

  private onPlayer(event: PlayerEvent): void {
    const { c } = this;
    if (event.type === "idle") {
      this.playing = false;
    } else {
      const unit = this.units.get(event.id);
      if (!unit) return;
      if (event.type === "started") {
        this.playing = true;
        if (!unit.aside) {
          // The log shows what was actually said, as it is said.
          this.assistant ??= { key: c.addTurn("assistant", "", { wait: this.lastTiming?.wait }), text: "", models: [] };
          const said = this.assistant;
          said.text += unit.text;
          c.scene.said(said.key, said.text);
          if (unit.model && !said.models.includes(unit.model)) said.models.push(unit.model);
          c.patchTurn(said.key, { text: said.text, models: said.models.join(" → ") });
        }
      } else {
        this.units.delete(event.id);
      }
      if (this.ws?.readyState === 1) this.ws.send(JSON.stringify({ type: "played", id: event.id, done: event.type === "done" }));
    }
    this.show();
  }

  private release(): void {
    const socket = this.ws;
    this.ws = null;
    if (socket && socket.readyState <= 1) socket.close();
    this.microphone?.getTracks().forEach((track) => track.stop());
    void this.sound?.context.close();
    this.microphone = this.sound = null;
    this.playing = false;
    this.units.clear();
  }

  setMuted(on: boolean): void {
    mute(this.microphone, on);
  }

  stop(): void {
    this.drop();
  }

  drop(): void {
    if (this.dropped) return;
    this.dropped = true;
    this.release();
    this.c.left(this);
  }
}
