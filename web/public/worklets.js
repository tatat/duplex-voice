// Audio in and out, on the audio thread. Everything is mono at the context's rate (24 kHz).

const FRAME = 480; // 20 ms to the server at a time
const FADE = 1200; // 50 ms: pausing, resuming and clearing never click
const READY = 1920; // 80 ms of somebody's voice waiting before it is begun: what comes a little late leaves no gap
const LATE = 9600; // 400 ms of it waiting is a voice heard late: all but the last READY is dropped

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

// The others in a room, each as it comes and all at once: a conversation, where what is late is worth less than
// what is said now (the model's voice, above, is played to its end however late).
class Voices extends AudioWorkletProcessor {
  constructor() {
    super();
    this.from = new Map(); // whose (a number) -> {queue: [samples], at, waiting, playing, stale}
    this.port.onmessage = ({ data }) => {
      if (!data.samples.length) return;
      let one = this.from.get(data.from);
      if (!one) this.from.set(data.from, (one = { queue: [], at: 0, waiting: 0, playing: false, stale: 0 }));
      one.stale = 0;
      one.queue.push(data.samples);
      one.waiting += data.samples.length;
      if (one.waiting > LATE) {
        while (one.queue.length > 1 && one.waiting - (one.queue[0].length - one.at) >= READY) {
          one.waiting -= one.queue.shift().length - one.at;
          one.at = 0;
        }
      }
      if (one.waiting >= READY) one.playing = true;
    };
  }

  process(inputs, outputs) {
    const out = outputs[0][0];
    for (const one of this.from.values()) {
      // Too little to begin with, and no more of it coming: the end of something, which would otherwise be heard at
      // the beginning of whatever is said next under that number (by then, maybe somebody else's).
      if (!one.playing && one.waiting && (one.stale += out.length) > LATE) {
        one.queue = [];
        one.at = one.waiting = 0;
      }
      for (let i = 0; one.playing && i < out.length; i++) {
        const head = one.queue[0];
        if (!head) {
          one.playing = false; // it ran out: more is waited for before it goes on, as at its beginning
          break;
        }
        out[i] += head[one.at++];
        one.waiting--;
        if (one.at >= head.length) {
          one.queue.shift();
          one.at = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("mic", Mic);
registerProcessor("voices", Voices);
registerProcessor("player", Player);
