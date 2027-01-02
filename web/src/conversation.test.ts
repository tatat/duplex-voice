// Whose voices are left out where this page plays the room's.

import { expect, test, vi } from "vitest";

vi.stubGlobal("fetch", async () => new Response(null, { status: 404 })); // (runtime.json, asked for as the page opens)
vi.stubGlobal("location", { search: "?room=r" });
vi.stubGlobal("localStorage", {});
let told: { began: (id: string) => void; ended: (why?: string) => void };
vi.mock("./extra", () => ({ Extra: class { constructor(_: string, __: string, on: typeof told) { told = on; } start() {} setMuted() {} stop(why?: string) { told.ended(why); } } }));
vi.mock("./stage", () => ({ Stage: class {} }));
const { Conversation } = await import("./conversation");

test("a second input of this page's own is not played here, nor what is left of the one before", () => {
  const c = new Conversation();
  (c as unknown as { engine: object }).engine = {};
  const roster = (ids: string[], voices: number[]) => c.members({ members: ids, floor: null, ids, voices });
  c.setExtra("shared");
  told.began("first");
  roster(["me", "other", "first"], [1, 2, 3]);
  expect([1, 2, 3].map((n) => c.hushes(n))).toEqual([false, false, true]);
  c.setExtra("device");
  expect(c.view.extra).toBe("device");
  told.began("second"); // told on its own connection, before this page's has told that the first has gone
  expect(c.hushes(3)).toBe(true);
  roster(["me", "other", "second"], [1, 2, 3]);
  expect([2, 3].map((n) => c.hushes(n))).toEqual([false, true]);
});

test("an input that becomes the microphone is no longer a second one: muted, it would still be heard", () => {
  const c = new Conversation();
  (c as unknown as { engine: object }).engine = {};
  const microphone = (deviceId: string, groupId: string) =>
    ({ getAudioTracks: () => [{ label: deviceId, getSettings: () => ({ deviceId, groupId }) }] }) as unknown as MediaStream;
  c.store.set({ mics: [["default", "1"], ["a", "1"], ["b", "2"]].map(([id, group]) => ({ id: id!, label: id!, group: group! })) });
  c.micNow(microphone("a", "1"));
  c.setExtra("b");
  expect(c.view.extra).toBe("b");
  c.micNow(microphone("b", "2"));
  expect(c.view.extra).toBe("");
  expect(c.view.turns.at(-1)!.text).toContain("追加の入力を終えました");
  c.setExtra("a");
  c.micNow(microphone("default", "1")); // the same one, by another name
  expect(c.view.extra).toBe("");
});

test("a second input is muted apart from the microphone, and another begins heard", () => {
  const c = new Conversation();
  (c as unknown as { engine: object }).engine = {};
  c.muteExtra(true);
  expect(c.view.extraMuted).toBe(false); // (there is none)
  c.setExtra("shared");
  c.muteExtra(true);
  expect([c.view.extraMuted, c.view.muted]).toEqual([true, false]);
  c.setExtra("device");
  expect(c.view.extraMuted).toBe(false);
});

test("what a call is given is kept, and ended when its device is heard here or is gone", async () => {
  const at = (kind: string, deviceId: string, groupId: string) => ({ kind, deviceId, groupId, label: deviceId });
  let devices = [at("audioinput", "m", "1"), at("audioinput", "bi", "2"), at("audiooutput", "bo", "2")];
  vi.stubGlobal("navigator", { mediaDevices: { enumerateDevices: async () => devices } });
  vi.stubGlobal("HTMLMediaElement", class { setSinkId() {} });
  const microphone = (deviceId: string, groupId: string) => ({ getAudioTracks: () => [{ label: deviceId, getSettings: () => ({ deviceId, groupId }) }] }) as unknown as MediaStream;
  const c = new Conversation();
  const setOutput = vi.fn();
  (c as unknown as { engine: object }).engine = { setOutput };
  await c.listMics();
  c.micNow(microphone("m", "1"));
  c.setOutput("bo");
  expect(setOutput).toHaveBeenLastCalledWith("bo");
  expect(new Conversation().view.output).toBe("bo");
  c.micNow(microphone("bi", "2"));
  expect(c.view.output).toBe("");
  expect(setOutput).toHaveBeenLastCalledWith("");
  expect(new Conversation().view.output).toBe("");
  expect(c.view.turns.at(-1)?.text).toContain("同じデバイス");

  c.micNow(microphone("m", "1"));
  c.setExtra("bi");
  c.setOutput("bo");
  await c.listMics();
  expect([c.view.extra, c.view.output]).toEqual(["bi", ""]);

  c.setExtra("");
  c.setOutput("bo");
  devices.push(at("audiooutput", "default", "2"));
  await c.listMics();
  expect(c.view.output).toBe("");
  expect(c.view.turns.at(-1)?.text).toContain("既定の出力");

  devices = [at("audioinput", "default", "1"), at("audiooutput", "bo", "2")];
  c.micNow(microphone("default", "1"));
  c.setOutput("bo");
  await c.listMics();
  expect(c.view.output).toBe("bo");
  devices = [at("audioinput", "default", "2"), at("audiooutput", "bo", "2")]; // the system's microphone is another now
  await c.listMics();
  expect(c.view.output).toBe("");

  c.setOutput("bo");
  devices = [{ ...at("audiooutput", "", ""), label: "" }]; // (as listed before the page may use a microphone)
  await c.listMics();
  expect(c.view.output).toBe("bo");
  devices = []; // the microphone went with it
  await c.listMics();
  expect(c.view.output).toBe("");
  expect(c.view.turns.at(-1)?.text).toContain("見つからない");
});
