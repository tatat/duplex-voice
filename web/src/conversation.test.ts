// Whose voices are left out where this page plays the room's.

import { expect, test, vi } from "vitest";

vi.stubGlobal("fetch", async () => new Response(null, { status: 404 })); // (runtime.json, asked for as the page opens)
vi.stubGlobal("location", { search: "?room=r" });
vi.stubGlobal("localStorage", {});
let told: { began: (id: string) => void; ended: (why?: string) => void };
vi.mock("./call", () => ({ Call: class { constructor(_: string, on: typeof told) { told = on; } start() {} stop() { told.ended(); } } }));
vi.mock("./stage", () => ({ Stage: class {} }));
const { Conversation } = await import("./conversation");

test("a call this page brings in is not played here, nor what is left of one it brought in before", () => {
  const c = new Conversation();
  (c as unknown as { engine: object }).engine = {};
  const roster = (ids: string[], voices: number[]) => c.members({ members: ids, floor: null, ids, voices });
  c.takeCall(true);
  told.began("first");
  roster(["me", "other", "first"], [1, 2, 3]);
  expect([1, 2, 3].map((n) => c.hushes(n))).toEqual([false, false, true]);
  c.takeCall(false);
  c.takeCall(true);
  told.began("second"); // told on its own connection, before this page's has told that the first has gone
  expect(c.hushes(3)).toBe(true);
  roster(["me", "other", "second"], [1, 2, 3]);
  expect([2, 3].map((n) => c.hushes(n))).toEqual([false, true]);
});
