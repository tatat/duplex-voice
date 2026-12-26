// What the room is told of the voice's units, as they come, are given to the player and are played, or dropped.

import { expect, test } from "vitest";
import { Units } from "./units";

/** Units, and what the room has been told of them: "1 begun", "1 done". */
function followed() {
  const told: string[] = [];
  return { told, units: new Units((unit, done) => void told.push(`${unit} ${done ? "done" : "begun"}`)) };
}

test("a unit is begun with its first push, and done with its last, once all of it has come", () => {
  const { told, units } = followed();
  units.begins(1);
  units.given(0);
  units.given(1);
  units.started(0);
  units.started(1);
  expect(told).toEqual(["1 begun"]);
  units.done(0);
  units.ended(1);
  expect(told).toEqual(["1 begun"]); // the last of it is still to be played
  units.done(1);
  expect(told).toEqual(["1 begun", "1 done"]);
});

test("a unit whose end comes after it was played is done then", () => {
  const { told, units } = followed();
  units.begins(1);
  units.given(0);
  units.started(0);
  units.done(0);
  expect(told).toEqual(["1 begun"]); // more of it may come
  units.ended(1);
  expect(told).toEqual(["1 begun", "1 done"]);
});

test("units are told apart, and of what belongs to none nothing is said", () => {
  const { told, units } = followed();
  units.given(0); // before any mark
  units.begins(1);
  units.given(1);
  units.ended(1);
  units.begins(0);
  units.given(2);
  units.begins(2);
  units.given(3);
  units.ended(2);
  for (const push of [0, 1, 2, 3]) {
    units.started(push);
    units.done(push);
  }
  expect(told).toEqual(["1 begun", "1 done", "2 begun", "2 done"]);
});

test("nothing more is said of what the room had thrown away", () => {
  const { told, units } = followed();
  units.begins(1);
  units.given(0);
  units.ended(1);
  units.begins(2);
  units.given(1);
  units.started(0);
  units.forget();
  units.done(0); // the player was just done with it
  units.given(2); // of no unit, until the next mark
  units.started(2);
  units.done(2);
  units.ended(2);
  expect(told).toEqual(["1 begun"]);
});

test("what the page drops by itself is said to be done with, but for the unit that is still coming", () => {
  const { told, units } = followed();
  units.begins(1);
  units.given(0);
  units.ended(1);
  units.begins(2);
  units.given(1);
  units.drop();
  expect(told).toEqual(["1 done"]);
  units.given(2); // more of the second: it begins here
  units.started(2);
  units.ended(2);
  units.done(2);
  expect(told).toEqual(["1 done", "2 begun", "2 done"]);
});

test("a unit that had begun when it was dropped does not begin again", () => {
  const { told, units } = followed();
  units.begins(1);
  units.given(0);
  units.started(0);
  units.drop();
  units.given(1);
  units.started(1);
  units.ended(1);
  units.done(1);
  expect(told).toEqual(["1 begun", "1 done"]);
});

test("a unit of which nothing more came after it was dropped is done with at its end", () => {
  const { told, units } = followed();
  units.begins(1);
  units.given(0);
  units.drop();
  expect(told).toEqual([]);
  units.ended(1);
  expect(told).toEqual(["1 done"]);
  units.begins(2); // one of which nothing came at all
  units.ended(2);
  expect(told).toEqual(["1 done"]);
});
