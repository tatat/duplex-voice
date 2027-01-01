// A second input, brought into the room beside this page's microphone: the other end of a call that goes on in another
// program, say. It is somebody in the room, heard and written down as such. It has a connection of its own, which only
// sends; the voice, and all that is told of the conversation, come over the page's own (engines/live.ts).

import { mute, openExtra, openFrames, SHARED } from "./audio";
import { roomSocket } from "./direct";
import { openPacker, type Packer } from "./opus";
import type { ExtraStart, LiveEvent } from "./protocol";

const STARTED = 15_000; // the room is there already: one that has not answered by now will not

export class Extra {
  private over = false;
  private started = false;
  private muted = false;
  private stream?: MediaStream;
  private context?: AudioContext;
  private packer: Packer | null = null;
  private socket?: WebSocket;
  private deadline?: ReturnType<typeof setTimeout>;

  /** `source`: as `openExtra` takes it. `began`: it is in the room, as `id`. `ended`: it is over, once; and why, where it was not asked to be. */
  constructor(private room: string, private source: string, private told: { began: (id: string) => void; ended: (why?: string) => void }) {}

  /** Brings it in; what is shared, the person is asked first. (As they choose it: a browser asks at no other time.) */
  async start(): Promise<void> {
    try {
      await this.open();
    } catch (error) {
      const { name = "", message = String(error) } = error instanceof Error ? error : {};
      let why: string | undefined = message;
      if (this.source === SHARED && name === "NotAllowedError") {
        // Turned away by the person themselves, there is nothing to tell them.
        why = /system/i.test(message) ? "OS の設定で、ブラウザーに画面とシステム音声の収録を許可してください。" : undefined;
      } else if (this.source === SHARED && name === "InvalidStateError") why = "もう一度選んでください。"; // too long after they clicked
      this.stop(why && `追加の入力を始められません: ${why}`);
    }
  }

  private async open(): Promise<void> {
    const stream = (this.stream = await openExtra(this.source));
    if (this.over) return this.release(); // the conversation ended while the person was being asked
    mute(stream, this.muted);
    for (const track of stream.getAudioTracks()) {
      track.onended = () => this.stop(this.source === SHARED ? undefined : "追加の入力が切れました。"); // ended from the browser's own bar, or unplugged
    }
    this.packer = await openPacker(
      (packet) => !this.muted && this.send(packet),
      () => {
        this.packer = null; // samples from here on, and the room is told so before the first of them
        this.send(JSON.stringify({ type: "session.packs", on: false }));
      },
    );
    if (this.over) return this.release();
    this.context = await openFrames(stream, (pcm) => {
      if (!this.started || this.muted) return; // (muted, the room has been told, and waits for nothing)
      if (this.packer) this.packer.pack(pcm);
      else this.send(pcm);
    });
    if (this.over) return this.release();
    const socket = (this.socket = await roomSocket(this.room));
    if (this.over) return this.release();
    this.deadline = setTimeout(() => this.stop("追加の入力を始められません: サーバーが答えません。"), STARTED);
    socket.onopen = () => socket.send(JSON.stringify({
      type: "start", room: this.room, extra: true, opus: this.packer !== null || undefined,
    } satisfies ExtraStart));
    socket.onmessage = ({ data }) => {
      if (typeof data !== "string") return;
      const event: LiveEvent = JSON.parse(data);
      if (event.type === "session.started") {
        clearTimeout(this.deadline);
        this.told.began(event.id); // before any of it is sent: the page is not to play it when it comes back
        this.started = true;
        if (this.muted) this.setMuted(true); // muted while it was being begun: it is told now
      } else if (event.type === "session.closed") this.stop();
      else if (event.type === "error") this.stop(`追加の入力を始められません: ${event.error?.message ?? data}`);
    };
    socket.onclose = () => this.stop(this.started ? "追加の入力が切れました。" : "追加の入力を始められません: 接続が閉じました。");
  }

  private send(data: string | ArrayBuffer | Uint8Array<ArrayBuffer>): void {
    if (this.started && this.socket?.readyState === 1) this.socket.send(data);
  }

  /** It is heard by nobody from here on, or again: what is shared stays so, and need not be chosen again. */
  setMuted(on: boolean): void {
    this.muted = on;
    if (this.stream) mute(this.stream, on);
    this.send(JSON.stringify({ type: "session.mute", on }));
  }

  stop(why?: string): void {
    if (this.over) return;
    this.send(JSON.stringify({ type: "session.close" }));
    this.over = true;
    this.release();
    this.told.ended(why);
  }

  private release(): void {
    clearTimeout(this.deadline);
    this.stream?.getTracks().forEach((track) => track.stop());
    void this.context?.close();
    this.packer?.close();
    if (this.socket) this.socket.onclose = this.socket.onmessage = this.socket.onopen = null;
    this.socket?.close();
    this.stream = this.context = this.socket = undefined;
    this.packer = null;
  }
}
