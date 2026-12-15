// The players on the audio thread (public/worklets.js), run here with a stand-in for the thread: what the model's
// says of what it was given, and in what order; and what the others' voices' plays of what comes, and when.

import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

interface Said { type: string; id?: number; last?: number | null }

function made(name: string) {
  const said: Said[] = [];
  const kinds: Record<string, new () => any> = {};
  class Processor {
    port = { onmessage: (_: { data: unknown }) => {}, postMessage: (message: Said) => void said.push(message) };
  }
  const source = readFileSync(new URL("../public/worklets.js", import.meta.url), "utf8");
  new Function("AudioWorkletProcessor", "registerProcessor", source)(Processor, (name: string, kind: new () => any) => (kinds[name] = kind));
  const one = new kinds[name]!();
  const tell = (data: unknown) => one.port.onmessage({ data });
  /** What it plays in the next `samples`. */
  const play = (samples: number): Float32Array => {
    const out = new Float32Array(samples);
    one.process([], [[out]]);
    return out;
  };
  return { said, tell, play };
}

const player = () => made("player");

test("it says when each unit begins and is done, and that nothing is left after the last it was given", () => {
  const { said, tell, play } = player();
  tell({ type: "push", id: 0, samples: new Float32Array(100) });
  tell({ type: "push", id: 1, samples: new Float32Array(100) });
  play(250);
  expect(said).toEqual([
    { type: "started", id: 0 }, { type: "done", id: 0 }, { type: "started", id: 1 }, { type: "done", id: 1 },
    { type: "idle", last: 1 },
  ]);
});

test("cleared, it says nothing is left of what it had been given by then, not of what comes after", () => {
  const { said, tell, play } = player();
  tell({ type: "push", id: 0, samples: new Float32Array(1000) });
  play(100);
  tell({ type: "clear" });
  tell({ type: "push", id: 1, samples: new Float32Array(100) }); // given before the page has heard of the clear
  expect(said.at(-1)).toEqual({ type: "idle", last: 0 }); // which the page can tell is not about unit 1
  play(200);
  expect(said.slice(-3)).toEqual([{ type: "started", id: 1 }, { type: "done", id: 1 }, { type: "idle", last: 1 }]);
});

test("paused, it plays nothing more once it has faded, and goes on from there when resumed", () => {
  const { said, tell, play } = player();
  tell({ type: "push", id: 0, samples: new Float32Array(2000) });
  tell({ type: "pause" });
  play(4000); // 1200 samples to fade out: the unit is not played to its end
  expect(said).toEqual([{ type: "started", id: 0 }]);
  tell({ type: "resume" });
  play(4000);
  expect(said.at(-1)).toEqual({ type: "idle", last: 0 });
});

/** `count` samples of somebody's voice, all `value`. */
const voice = (from: number, count: number, value: number) => ({ from, samples: new Float32Array(count).fill(value) });
/** How many samples of what was played are (about) `value`. */
const heard = (out: Float32Array, value: number) => out.filter((x) => Math.abs(x - value) < 1e-6).length;

test("somebody's voice is begun once 80 ms of it is there, and waited for again when it runs out", () => {
  const { tell, play } = made("voices");
  for (let i = 0; i < 3; i++) tell(voice(1, 480, 0.5));
  expect(heard(play(480), 0.5)).toBe(0); // 60 ms: not yet
  tell(voice(1, 480, 0.5));
  expect(heard(play(2400), 0.5)).toBe(1920); // all of it, and then nothing
  tell(voice(1, 480, 0.5));
  expect(heard(play(480), 0.5)).toBe(0); // as at its beginning
});

test("the end of something, too little to begin with, is not heard at the beginning of what is said next", () => {
  const { tell, play } = made("voices");
  for (let i = 0; i < 3; i++) tell(voice(1, 480, 0.1)); // 60 ms, and no more
  play(12000); // half a second
  for (let i = 0; i < 4; i++) tell(voice(1, 480, 0.9));
  const out = play(4800);
  expect(heard(out, 0.1)).toBe(0);
  expect(heard(out, 0.9)).toBe(1920);
});

test("nothing is made of a frame with no samples in it", () => {
  const { tell, play } = made("voices");
  for (let i = 0; i < 50; i++) tell(voice(1, 0, 0));
  tell(voice(1, 1920, 0.5));
  const out = play(2400);
  expect(heard(out, 0.5)).toBe(1920);
  expect(out.some(Number.isNaN)).toBe(false);
});

test("two voices at once are both heard", () => {
  const { tell, play } = made("voices");
  tell(voice(1, 1920, 0.25));
  tell(voice(2, 1920, 0.5));
  expect(heard(play(1920), 0.75)).toBe(1920);
});

test("a voice that is behind goes on from what was said last", () => {
  const { tell, play } = made("voices");
  for (let i = 0; i < 20; i++) tell(voice(1, 480, 0.1)); // 400 ms waiting: late, but not yet too late
  tell(voice(1, 480, 0.9));
  const out = play(4800);
  expect(heard(out, 0.1)).toBe(1440); // the last 80 ms of what there was: 60 ms of the old
  expect(heard(out, 0.9)).toBe(480); // and what came just now
});
