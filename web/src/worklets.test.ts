// The player on the audio thread (public/worklets.js), run here with a stand-in for the thread: what it says of
// what it was given, and in what order.

import { readFileSync } from "node:fs";
import { expect, test } from "vitest";

interface Said { type: string; id?: number; last?: number | null }

function player() {
  const said: Said[] = [];
  const made: Record<string, new () => any> = {};
  class Processor {
    port = { onmessage: (_: { data: unknown }) => {}, postMessage: (message: Said) => void said.push(message) };
  }
  const source = readFileSync(new URL("../public/worklets.js", import.meta.url), "utf8");
  new Function("AudioWorkletProcessor", "registerProcessor", source)(Processor, (name: string, kind: new () => any) => (made[name] = kind));
  const one = new made.player!();
  const tell = (data: unknown) => one.port.onmessage({ data });
  const play = (samples: number) => one.process([], [[new Float32Array(samples)]]);
  return { said, tell, play };
}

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
