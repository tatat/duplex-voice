// A microphone packed for the way to a room, and the others' voices unpacked where they are heard: Opus, by the
// browser's own codecs (WebCodecs). A frame of the microphone (20 ms, 960 bytes as samples) is some 120 bytes so.
// The room unpacks it for the model and its ears, and passes the packet on to the others as it is. Where a browser
// has no such codec, or not this one, there is none: the samples are sent, and passed on, as they are.

const RATE = 24000;
const PACKING: AudioEncoderConfig = {
  codec: "opus", sampleRate: RATE, numberOfChannels: 1, bitrate: 48000, opus: { frameDuration: 20000, format: "opus" },
};
const UNPACKING: AudioDecoderConfig = { codec: "opus", sampleRate: RATE, numberOfChannels: 1 };

async function can(supported: () => Promise<{ supported?: boolean }>): Promise<boolean> {
  try {
    return (await supported()).supported === true;
  } catch {
    return false; // a configuration it does not know is, to some, an error
  }
}

export interface Packer {
  /** A frame of the microphone, as 16-bit samples: its packet is given to `packed` when it is made. */
  pack(pcm: ArrayBuffer): void;
  close(): void;
}

/** What packs this page's microphone, or null where the browser cannot. `failed`: it could at first, and cannot any more. */
export async function openPacker(packed: (packet: Uint8Array<ArrayBuffer>) => void, failed: () => void): Promise<Packer | null> {
  if (typeof AudioEncoder === "undefined" || !(await can(() => AudioEncoder.isConfigSupported(PACKING)))) return null;
  let at = 0;
  const encoder = new AudioEncoder({
    output: (chunk) => {
      const packet = new Uint8Array(chunk.byteLength);
      chunk.copyTo(packet);
      packed(packet);
    },
    error: failed,
  });
  encoder.configure(PACKING);
  return {
    pack(pcm) {
      if (encoder.state !== "configured") return;
      const frames = pcm.byteLength / 2;
      const audio = new AudioData({ format: "s16", sampleRate: RATE, numberOfFrames: frames, numberOfChannels: 1, timestamp: at, data: pcm });
      at += (frames * 1e6) / RATE;
      encoder.encode(audio);
      audio.close();
    },
    close() {
      if (encoder.state !== "closed") encoder.close();
    },
  };
}

/** Whether this browser can unpack the others' voices. */
export function canUnpack(): Promise<boolean> {
  return typeof AudioDecoder === "undefined" ? Promise.resolve(false) : can(() => AudioDecoder.isConfigSupported(UNPACKING));
}

/** One person's voice, unpacked as it comes: each packet's samples are given to `heard`, at the page's rate. */
export class Unpacker {
  private decoder: AudioDecoder | null = null;
  private at = 0;
  private closed = false;

  constructor(private heard: (samples: Float32Array) => void) {}

  unpack(packet: ArrayBuffer): void {
    if (this.closed) return;
    // One that a packet was too much for is closed for good: the next packet has another.
    if (!this.decoder || this.decoder.state === "closed") {
      this.decoder = new AudioDecoder({
        output: (audio) => {
          const samples = new Float32Array(audio.numberOfFrames);
          audio.copyTo(samples, { planeIndex: 0, format: "f32-planar" });
          const rate = audio.sampleRate;
          audio.close();
          if (!this.closed) this.heard(atRate(samples, rate));
        },
        error: () => {},
      });
      this.decoder.configure(UNPACKING);
    }
    this.decoder.decode(new EncodedAudioChunk({ type: "key", timestamp: this.at, data: packet }));
    this.at += 20000;
  }

  close(): void {
    this.closed = true;
    if (this.decoder && this.decoder.state !== "closed") this.decoder.close();
  }
}

/** Samples at `rate`, at the page's own. A decoder gives Opus at 48 kHz whatever it was packed at: there is nothing
 *  above what 24 kHz holds in what was packed at 24 kHz, so every other sample is all of it. */
export function atRate(samples: Float32Array, rate: number): Float32Array {
  if (rate === RATE) return samples;
  const out = new Float32Array(Math.floor((samples.length * RATE) / rate));
  if (rate === 2 * RATE) {
    for (let i = 0; i < out.length; i++) out[i] = samples[2 * i]!;
    return out;
  }
  for (let i = 0; i < out.length; i++) {
    const where = (i * rate) / RATE;
    const before = Math.floor(where);
    const a = samples[before]!;
    out[i] = a + ((samples[Math.min(before + 1, samples.length - 1)]! - a) * (where - before));
  }
  return out;
}
