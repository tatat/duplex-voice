// What a call in another app is given: the voice and the microphone, whatever is muted here.

import { beforeEach, expect, test, vi } from "vitest";
import { CallOutput } from "./output";

class Track {
  enabled = true;
  stopped = false;
  copies: Track[] = [];
  clone() {
    const copy = new Track();
    copy.enabled = this.enabled;
    this.copies.push(copy);
    return copy;
  }
  stop() { this.stopped = true; }
}
class Stream {
  constructor(private tracks: Track[]) {}
  getAudioTracks() { return this.tracks; }
  getTracks() { return this.tracks; }
}
const node = () => ({ connect: vi.fn(), disconnect: vi.fn() });
const mix = { stream: "mix" };
let steps: string[];
let sink: () => Promise<void>;
let sources: ReturnType<typeof node>[];
let voice: ReturnType<typeof node>;
let output: CallOutput;

vi.stubGlobal("MediaStream", Stream);
vi.stubGlobal("Audio", class {
  set srcObject(what: unknown) { steps.push(what ? "given" : "taken"); }
  async setSinkId(device: string) { await sink(); steps.push(`to ${device}`); }
  async play() { steps.push("play"); }
  pause() { steps.push("pause"); }
});

beforeEach(() => {
  steps = [];
  sources = [];
  sink = async () => {};
  voice = node();
  const context = { createMediaStreamDestination: () => mix, createMediaStreamSource: () => (sources.push(node()), sources.at(-1)) };
  output = new CallOutput(context as unknown as AudioContext, voice as unknown as AudioNode);
});
const mic = (track: Track) => new Stream([track]) as unknown as MediaStream;

test("the voice and the microphone are played into the device, and nothing before it is the device's", async () => {
  await output.start("b", mic(new Track()));
  expect(steps).toEqual(["to b", "given", "play"]);
  expect(voice.connect).toHaveBeenCalledWith(mix);
  expect(sources[0]!.connect).toHaveBeenCalledWith(mix);
});

test("the microphone muted here is heard by the call", async () => {
  const track = new Track();
  track.enabled = false;
  await output.start("b", mic(track));
  expect(track.copies[0]!.enabled).toBe(true);
  expect(track.enabled).toBe(false);
});

test("another microphone takes the place of the one before, whose copy is let go of", async () => {
  const [first, second] = [new Track(), new Track()];
  await output.start("b", mic(first));
  output.use(mic(second));
  expect([first.copies[0]!.stopped, first.stopped, second.copies[0]!.stopped]).toEqual([true, false, false]);
  expect(sources[0]!.disconnect).toHaveBeenCalled();
  output.stop();
  output.use(mic(first)); // (a switch that was under way)
  expect(first.copies.length).toBe(1);
  expect(second.copies[0]!.stopped).toBe(true);
  expect(voice.disconnect).toHaveBeenCalledWith(mix);
});

test("a microphone changed while the device is being reached is the one the call hears", async () => {
  let reached = () => {};
  sink = () => new Promise((resolve) => (reached = resolve));
  const [first, second] = [new Track(), new Track()];
  const starting = output.start("b", mic(first));
  output.use(mic(second));
  reached();
  await starting;
  expect([first.copies.length, second.copies.length]).toEqual([0, 1]);
});

test("stopped while the device is being reached, it takes no microphone", async () => {
  let reached = () => {};
  sink = () => new Promise((resolve) => (reached = resolve));
  const track = new Track();
  const starting = output.start("b", mic(track));
  output.use(mic(track));
  output.stop();
  reached();
  await starting;
  expect(track.copies).toEqual([]);
  expect(voice.disconnect).not.toHaveBeenCalled(); // (it throws for what is not connected)
  expect(steps).not.toContain("play");
});
