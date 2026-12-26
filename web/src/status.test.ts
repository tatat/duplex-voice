// What the bar says of the conversation, as words, sound and questions to the expert come and go.

import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { StateName } from "./conversation";
import { Status } from "./status";

beforeEach(() => void vi.useFakeTimers());
afterEach(() => void vi.useRealTimers());

function begun() {
  const seen: { now: StateName } = { now: "connecting" };
  const status = new Status((state) => (seen.now = state));
  status.begin();
  return { seen, status };
}

test("the voice speaks for as long as it is played", () => {
  const { seen, status } = begun();
  status.plays(true);
  vi.advanceTimersByTime(10_000);
  expect(seen.now).toBe("speaking");
  status.plays(false);
  vi.advanceTimersByTime(300); // between two phrases
  expect(seen.now).toBe("speaking");
  vi.advanceTimersByTime(300);
  expect(seen.now).toBe("idle");
});

test("while the expert is asked it is thinking, but for what is said and heard meanwhile", () => {
  const { seen, status } = begun();
  status.hears();
  status.asks(true);
  expect(seen.now).toBe("hearing");
  vi.advanceTimersByTime(1300);
  expect(seen.now).toBe("thinking");
  status.plays(true); // a word to wait by
  expect(seen.now).toBe("speaking");
  status.plays(false);
  vi.advanceTimersByTime(600);
  expect(seen.now).toBe("thinking");
  status.asks(false);
  expect(seen.now).toBe("idle");
});

test("a voice cut off is not speaking any more, and one held listens", () => {
  const { seen, status } = begun();
  status.plays(true);
  status.holds(true);
  expect(seen.now).toBe("hearing");
  status.holds(false);
  expect(seen.now).toBe("speaking");
  status.cut();
  expect(seen.now).toBe("idle");
  status.holds(true); // before any of the voice has come
  expect(seen.now).toBe("hearing");
  status.holds(false);
  status.plays(false); // the player says so too, a moment later
  expect(seen.now).toBe("idle");
});

test("a voice that comes silence and all speaks while it sounds", () => {
  const { seen, status } = begun();
  status.sounds(250);
  vi.advanceTimersByTime(700);
  expect(seen.now).toBe("speaking");
  vi.advanceTimersByTime(100);
  expect(seen.now).toBe("idle");
});

test("nothing is said before the session has answered, nor after it is over", () => {
  const seen: StateName[] = [];
  const status = new Status((state) => void seen.push(state));
  status.asks(true); // the room was asking when this page came in
  expect(seen).toEqual([]);
  status.begin();
  status.hears();
  status.end();
  vi.advanceTimersByTime(5000);
  status.asks(false);
  expect(seen).toEqual(["thinking", "hearing"]);
});
