// What a decoder gives, brought to the page's rate.

import { expect, test } from "vitest";
import { atRate } from "./opus";

test("at the page's own rate, the samples are as they came", () => {
  const samples = Float32Array.of(0.1, 0.2, 0.3);
  expect(atRate(samples, 24000)).toBe(samples);
});

test("at twice the rate, every other sample is kept: a frame is as long as it was", () => {
  const samples = Float32Array.from({ length: 960 }, (_, i) => i);
  const out = atRate(samples, 48000);
  expect(out.length).toBe(480);
  expect([out[0], out[1], out[479]]).toEqual([0, 2, 958]);
});

test("at any other rate, what lies between two samples is between them", () => {
  const out = atRate(Float32Array.from({ length: 320 }, (_, i) => i), 16000); // 20 ms
  expect(out.length).toBe(480);
  expect(out[3]).toBeCloseTo(2);
  expect(out[1]).toBeCloseTo(2 / 3);
});
