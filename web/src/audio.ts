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

/** A microphone muted is still open, and gives silence: whatever takes its frames goes on at the same pace. */
export function mute(microphone: MediaStream | null | undefined, on: boolean): void {
  microphone?.getAudioTracks().forEach((track) => (track.enabled = !on));
}

export interface Sound {
  context: AudioContext;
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
