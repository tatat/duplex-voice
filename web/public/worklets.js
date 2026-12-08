// Audio in and out, on the audio thread. Everything is mono at the context's rate (24 kHz).

const FRAME = 480; // 20 ms to the server at a time
const FADE = 1200; // 50 ms: pausing, resuming and clearing never click

class Mic extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Int16Array(FRAME);
    this.fill = 0;
    this.peak = 0;
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input) return true;
    for (let i = 0; i < input.length; i++) {
      const x = Math.max(-1, Math.min(1, input[i]));
      this.peak = Math.max(this.peak, Math.abs(x));
      this.frame[this.fill++] = x * 32767;
      if (this.fill === FRAME) {
        const out = this.frame.slice();
        this.port.postMessage({ pcm: out.buffer, peak: this.peak }, [out.buffer]);
        this.fill = 0;
        this.peak = 0;
      }
    }
    return true;
  }
}

class Player extends AudioWorkletProcessor {
  constructor() {
    super();
    this.queue = []; // {id, samples, at}
    this.tail = null; // what a clear cut off, fading out
    this.tailAt = 0;
    this.paused = false;
    this.gain = 1;
    this.last = null; // the unit last given
    this.port.onmessage = ({ data }) => {
      if (data.type === "push") {
        this.last = data.id;
        this.queue.push({ id: data.id, samples: data.samples, at: 0 });
      } else if (data.type === "pause") {
        this.paused = true;
      } else if (data.type === "resume") {
        this.paused = false;
      } else if (data.type === "clear") {
        const head = this.queue[0];
        if (head && head.at > 0 && this.gain > 0) {
          const rest = head.samples.subarray(head.at, head.at + FADE);
          this.tail = new Float32Array(rest.length);
          for (let i = 0; i < rest.length; i++) this.tail[i] = rest[i] * this.gain * (1 - i / rest.length);
          this.tailAt = 0;
        }
        this.queue = [];
        this.paused = false;
        this.gain = 1;
        this.port.postMessage({ type: "idle", last: this.last });
      }
    };
  }

  process(inputs, outputs) {
    const out = outputs[0][0];
    for (let i = 0; i < out.length; i++) {
      let x = 0;
      if (this.tail) {
        x = this.tail[this.tailAt++];
        if (this.tailAt >= this.tail.length) this.tail = null;
      }
      const target = this.paused ? 0 : 1;
      if (this.gain < target) this.gain = Math.min(target, this.gain + 1 / FADE);
      else if (this.gain > target) this.gain = Math.max(target, this.gain - 1 / FADE);
      const head = this.queue[0];
      if (head && this.gain > 0) {
        if (head.at === 0) this.port.postMessage({ type: "started", id: head.id });
        x += head.samples[head.at++] * this.gain;
        if (head.at >= head.samples.length) {
          this.queue.shift();
          this.port.postMessage({ type: "done", id: head.id });
          if (!this.queue.length) this.port.postMessage({ type: "idle", last: this.last });
        }
      }
      out[i] = x;
    }
    return true;
  }
}

registerProcessor("mic", Mic);
registerProcessor("player", Player);
