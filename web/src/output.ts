// What a call in another app is given as this end of it: the model's voice and the person's microphone, mixed and
// played into a device that the app takes for a microphone (a virtual one, such as BlackHole).

/** Whether this browser can play into a device other than its own choice. */
export function canRoute(): boolean {
  return "setSinkId" in (globalThis.HTMLMediaElement?.prototype ?? {});
}

export class CallOutput {
  private mix: MediaStreamAudioDestinationNode;
  private audio = new Audio();
  private own?: { stream: MediaStream; source: MediaStreamAudioSourceNode };
  private microphone?: MediaStream; // the one wanted by now
  private joined = false;
  private over = false;

  constructor(private context: AudioContext, private voice: AudioNode) {
    this.mix = context.createMediaStreamDestination();
  }

  async start(device: string, microphone: MediaStream): Promise<void> {
    this.microphone = microphone;
    await this.audio.setSinkId(device); // before it has anything to play: none of it is to come from the speakers
    if (this.over) return;
    this.joined = true;
    this.voice.connect(this.mix);
    this.use(this.microphone);
    this.audio.srcObject = this.mix.stream;
    await this.audio.play();
  }

  /** The microphone the call hears from here on. It is a copy, which is not muted with the one it is of: muted for
   *  the model, the person goes on talking to the call (whose app has a mute of its own). */
  use(microphone: MediaStream): void {
    this.microphone = microphone;
    if (!this.joined || this.over) return; // (it is taken once the device is reached)
    this.letGo();
    const stream = new MediaStream(microphone.getAudioTracks().map((track) => track.clone()));
    stream.getAudioTracks().forEach((track) => (track.enabled = true));
    const source = this.context.createMediaStreamSource(stream);
    source.connect(this.mix);
    this.own = { stream, source };
  }

  stop(): void {
    if (this.over) return;
    this.over = true;
    this.audio.pause();
    this.audio.srcObject = null;
    if (this.joined) this.voice.disconnect(this.mix); // (it throws for what is not connected)
    this.letGo();
  }

  private letGo(): void {
    this.own?.source.disconnect();
    this.own?.stream.getTracks().forEach((track) => track.stop());
    this.own = undefined;
  }
}
