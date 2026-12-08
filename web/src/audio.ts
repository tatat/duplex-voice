// The microphone and the player, as every engine uses them: mono at 24 kHz, in 20 ms frames, on the audio thread
// (public/worklets.js, which a browser loads by its address, so it is not bundled with the rest).

/** A frame of the microphone, and how loud it was at its loudest. */
export interface MicFrame {
  pcm: ArrayBuffer;
  peak: number;
}

/** What the player says of what it was given to play: a unit begun or done, or nothing left. */
export type PlayerEvent = { type: "started" | "done"; id: number } | { type: "idle" };

export type PlayerOrder = { type: "push"; id: number; samples: Float32Array } | { type: "pause" | "resume" | "clear" };

/** The microphone chosen; `gone()` is told, and the browser's own is opened, if that one is not there any more. */
export async function openMicrophone(device: string, gone: () => void = () => {}): Promise<MediaStream> {
  const open = (deviceId?: ConstrainDOMString) => navigator.mediaDevices.getUserMedia({
    audio: { deviceId, channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  if (!device) return open();
  try {
    return await open({ exact: device });
  } catch (error) {
    if (!(error instanceof DOMException) || !["OverconstrainedError", "NotFoundError"].includes(error.name)) throw error;
    gone();
    return open();
  }
}

export interface Sound {
  context: AudioContext;
  /** Each frame of the microphone, as it is filled. */
  onFrame: (heard: (frame: MicFrame) => void) => void;
  onPlayer: (said: (event: PlayerEvent) => void) => void;
  play: (order: PlayerOrder) => void;
}

/** The microphone into frames, and a player to the speakers. */
export async function openSound(microphone: MediaStream): Promise<Sound> {
  const context = new AudioContext({ sampleRate: 24000 });
  try {
    await context.audioWorklet.addModule("worklets.js");
    const mic = new AudioWorkletNode(context, "mic", { numberOfInputs: 1, numberOfOutputs: 0 });
    context.createMediaStreamSource(microphone).connect(mic);
    const player = new AudioWorkletNode(context, "player", { numberOfInputs: 0, numberOfOutputs: 1, outputChannelCount: [1] });
    player.connect(context.destination);
    return {
      context,
      onFrame: (heard) => (mic.port.onmessage = ({ data }: MessageEvent<MicFrame>) => heard(data)),
      onPlayer: (said) => (player.port.onmessage = ({ data }: MessageEvent<PlayerEvent>) => said(data)),
      play: (order) => player.port.postMessage(order, order.type === "push" ? [order.samples.buffer] : []),
    };
  } catch (error) {
    void context.close(); // nobody else holds it yet
    throw error;
  }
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
