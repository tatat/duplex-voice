// The microphone and the players (the model's voice; in a room, the others'), as every engine uses them: mono at
// 24 kHz, in 20 ms frames, on the audio thread
// (public/worklets.js, which a browser loads by its address, so it is not bundled with the rest).

/** A frame of the microphone, and how loud it was at its loudest. */
export interface MicFrame {
  pcm: ArrayBuffer;
  peak: number;
}

/** What the player says of what it was given to play: a unit begun or done, or nothing left (`last`: the unit it
 *  was last given when it said so, so that one told late is not taken to be about what was given since). */
export type PlayerEvent = { type: "started" | "done"; id: number } | { type: "idle"; last: number | null };

export type PlayerOrder = { type: "push"; id: number; samples: Float32Array } | { type: "pause" | "resume" | "clear" };

/** The microphone chosen. If that one is not there any more: with `gone`, it is told and the browser's own is opened;
 *  without, that is what went wrong. */
export async function openMicrophone(device: string, gone?: () => void): Promise<MediaStream> {
  const open = (deviceId?: ConstrainDOMString) => navigator.mediaDevices.getUserMedia({
    audio: { deviceId, channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  if (!device) return open();
  try {
    return await open({ exact: device });
  } catch (error) {
    if (!gone || !(error instanceof DOMException) || !["OverconstrainedError", "NotFoundError"].includes(error.name)) throw error;
    gone();
    return open();
  }
}

/** A microphone (or a second input) muted is still open, and gives silence: whatever takes its frames goes on at the same pace. */
export function mute(microphone: MediaStream | null | undefined, on: boolean): void {
  microphone?.getAudioTracks().forEach((track) => (track.enabled = !on));
}

/** An audio input (or output), as the browser lists it. `group`: which machine it is of. */
export interface Input {
  id: string;
  label: string;
  group: string;
}

/** What some browsers list an input as once more, beside its own id: the one the system uses, for all or for calls. */
export const ALIASES = ["default", "communications"];

/** Whether `input` is what is heard through `used`, which may be known by an alias: it is then told by its group. */
export function isSame(input: Input, used: Pick<Input, "id" | "group">): boolean {
  return input.id === used.id || (ALIASES.includes(used.id) && input.group === used.group);
}

/** Whether an input and an output are of one machine: of a virtual one, what is played into the output is heard
 *  from the input. */
export function isLoop(one: Pick<Input, "group"> | undefined, other: Pick<Input, "group"> | undefined): boolean {
  return Boolean(one?.group) && one?.group === other?.group;
}

/** What is heard beside the microphone: the computer's sound as the browser shares it, or a device by its id. */
export const SHARED = "shared";

/** Whether this browser can take the computer's sound without what this page plays: with it, the model would hear its
 *  own voice as somebody's. */
export function canShare(): boolean {
  const devices = globalThis.navigator?.mediaDevices as Partial<MediaDevices> | undefined; // (a phone's has no getDisplayMedia)
  return Boolean(devices?.getDisplayMedia && "restrictOwnAudio" in (devices.getSupportedConstraints?.() ?? {}));
}

/** A second input, beside the microphone: SHARED, or a device. */
export function openExtra(source: string): Promise<MediaStream> {
  if (source === SHARED) return openShared();
  // What this page plays may come back in it (another microphone hears the speakers): that is taken out as from the
  // microphone. The rest is left as it is: it may be no voice in a room, but a call, clean already.
  return navigator.mediaDevices.getUserMedia({
    audio: { deviceId: { exact: source }, channelCount: 1, echoCancellation: true, noiseSuppression: false, autoGainControl: false },
  });
}

// The sound of the computer but this page's own, as the person shares it (a screen with its sound; or one tab, with
// that tab's). The picture that comes with it is let go of at once: the sound goes on without it.
async function openShared(): Promise<MediaStream> {
  const stream = await navigator.mediaDevices.getDisplayMedia({
    video: { displaySurface: "monitor" },
    audio: { echoCancellation: false, noiseSuppression: false, autoGainControl: false, restrictOwnAudio: true },
    systemAudio: "include", monitorTypeSurfaces: "include", selfBrowserSurface: "exclude",
  } as DisplayMediaStreamOptions); // (the last few are not in every version of the types)
  stream.getVideoTracks().forEach((track) => track.stop());
  if (!stream.getAudioTracks().length) throw new Error("音声が共有されていません。「画面全体」を選び、システム音声の共有をオンにしてください。");
  return stream;
}

/** A sound into frames, as the microphone's are, for as long as the context given back is open. */
export async function openFrames(stream: MediaStream, heard: (pcm: ArrayBuffer) => void): Promise<AudioContext> {
  const context = new AudioContext({ sampleRate: 24000 });
  try {
    await running(context);
    await context.audioWorklet.addModule("worklets.js");
    // (Both sides of a stereo sound as one: the worklet takes the first channel it is given.)
    const mic = new AudioWorkletNode(context, "mic", { numberOfInputs: 1, numberOfOutputs: 0, channelCount: 1, channelCountMode: "explicit" });
    mic.port.onmessage = ({ data }: MessageEvent<MicFrame>) => heard(data.pcm);
    context.createMediaStreamSource(new MediaStream(stream.getAudioTracks())).connect(mic);
    return context;
  } catch (error) {
    void context.close();
    throw error;
  }
}

export interface Sound {
  context: AudioContext;
  /** The model's voice, as it is played. */
  voice: AudioNode;
  /** Each frame of the microphone, as it is filled. */
  onFrame: (heard: (frame: MicFrame) => void) => void;
  onPlayer: (said: (event: PlayerEvent) => void) => void;
  play: (order: PlayerOrder) => void;
  /** More of somebody's voice (`from`: the number the room knows it by), played as it comes, over whatever else is. */
  hear: (from: number, samples: Float32Array) => void;
  /** Another microphone from here on, in place of the one there was (which is the caller's to stop). */
  use: (microphone: MediaStream) => void;
}

/** The microphone into frames, and a player to the speakers. */
export async function openSound(microphone: MediaStream): Promise<Sound> {
  const context = new AudioContext({ sampleRate: 24000 });
  try {
    await running(context);
    await context.audioWorklet.addModule("worklets.js");
    const mic = new AudioWorkletNode(context, "mic", { numberOfInputs: 1, numberOfOutputs: 0 });
    let source = context.createMediaStreamSource(microphone);
    source.connect(mic);
    const player = new AudioWorkletNode(context, "player", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] });
    player.connect(context.destination);
    const voices = new AudioWorkletNode(context, "voices", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] });
    voices.connect(context.destination);
    return {
      context,
      voice: player,
      onFrame: (heard) => (mic.port.onmessage = ({ data }: MessageEvent<MicFrame>) => heard(data)),
      onPlayer: (said) => (player.port.onmessage = ({ data }: MessageEvent<PlayerEvent>) => said(data)),
      play: (order) => player.port.postMessage(order, order.type === "push" ? [order.samples.buffer] : []),
      hear: (from, samples) => voices.port.postMessage({ from, samples }, [samples.buffer]),
      use: (microphone) => {
        source.disconnect();
        source = context.createMediaStreamSource(microphone);
        source.connect(mic);
      },
    };
  } catch (error) {
    void context.close(); // nobody else holds it yet
    throw error;
  }
}

// A context made after the microphone was waited for is, to some browsers (Safari), not made by the person's own
// hand, and is left suspended: the socket would be open and nothing heard or played. It is started, and said if it
// cannot be; and started again when the browser stops it (the page put away and brought back).
async function running(context: AudioContext): Promise<void> {
  if (context.sampleRate !== 24000) throw new Error(`このブラウザーでは音声を 24 kHz で扱えません（${context.sampleRate} Hz）。`);
  if (context.state !== "running") {
    await Promise.race([context.resume(), new Promise((resolve) => setTimeout(resolve, 3000))]);
  }
  if (context.state !== "running") {
    throw new Error("音声を始められません。ページをクリックしてから、もう一度始めてください。");
  }
  context.onstatechange = () => {
    if (context.state !== "running" && context.state !== "closed") void context.resume().catch(() => {});
  };
}

/** 16-bit samples as the player takes them, and how loud the loudest is. */
export function toFloat(pcm: Int16Array): { samples: Float32Array; peak: number } {
  const samples = new Float32Array(pcm.length);
  let peak = 0;
  for (let i = 0; i < pcm.length; i++) {
    const x = pcm[i]! / 32768;
    samples[i] = x;
    peak = Math.max(peak, Math.abs(x));
  }
  return { samples, peak };
}
