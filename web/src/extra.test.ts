// A second input on its way into the room: when it is sent, and how it ends.

import { beforeEach, expect, test, vi } from "vitest";

const track = { stop: vi.fn(), enabled: true, onended: null as (() => void) | null };
const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
const context = { close: vi.fn() };
const openExtra = vi.fn(async (_: string) => stream);
let heard: (pcm: ArrayBuffer) => void = () => {};
vi.mock("./audio", () => ({
  mute: (of: typeof stream, on: boolean) => of.getAudioTracks().forEach((one) => (one.enabled = !on)),
  SHARED: "shared",
  openExtra: (source: string) => openExtra(source),
  openFrames: async (_: unknown, on: typeof heard) => ((heard = on), context),
}));
vi.mock("./opus", () => ({ openPacker: async () => null }));
const socket = { readyState: 1, sent: [] as unknown[], send(data: unknown) { this.sent.push(data); }, close: vi.fn() } as any;
vi.mock("./direct", () => ({ roomSocket: async () => socket }));

const { Extra } = await import("./extra");
const began = vi.fn(), ended = vi.fn();
const frame = new ArrayBuffer(960);

beforeEach(() => {
  vi.clearAllMocks();
  socket.sent = [];
  track.onended = null;
});

async function begun() {
  const extra = new Extra("r", "shared", { began, ended });
  await extra.start();
  socket.onopen();
  heard(frame); // before the room has let it in
  expect(socket.sent.map((one: string) => JSON.parse(one))).toEqual([{ type: "start", room: "r", extra: true }]);
  socket.onmessage({ data: JSON.stringify({ type: "session.started", id: "x" }) });
  return extra;
}

test("it is sent once the room has said who it is, and ends when the person says so", async () => {
  const extra = await begun();
  expect(began).toHaveBeenCalledWith("x");
  heard(frame);
  expect(socket.sent[1]).toBe(frame);
  extra.stop();
  extra.stop();
  expect(JSON.parse(socket.sent[2])).toEqual({ type: "session.close" });
  expect(ended.mock.calls).toEqual([[undefined]]);
  expect(track.stop).toHaveBeenCalled();
  expect(context.close).toHaveBeenCalled();
  expect(socket.close).toHaveBeenCalled();
});

test("muted, nothing of it is sent, and the room is told; what is shared stays so", async () => {
  const extra = await begun();
  extra.setMuted(true);
  heard(frame);
  expect(track.enabled).toBe(false);
  extra.setMuted(false);
  heard(frame);
  expect(track.enabled).toBe(true);
  expect(socket.sent.slice(1).map((one: unknown) => (typeof one === "string" ? JSON.parse(one) : one))).toEqual([
    { type: "session.mute", on: true }, { type: "session.mute", on: false }, frame,
  ]);
  expect(track.stop).not.toHaveBeenCalled();
});

test("muted before the room has let it in, it is told so then, before anything is sent", async () => {
  const extra = new Extra("r", "shared", { began, ended });
  extra.setMuted(true);
  await extra.start();
  expect(track.enabled).toBe(false);
  socket.onopen();
  socket.onmessage({ data: JSON.stringify({ type: "session.started", id: "x" }) });
  heard(frame);
  expect(socket.sent.slice(1).map((one: string) => JSON.parse(one))).toEqual([{ type: "session.mute", on: true }]);
});

test("sharing stopped from the browser's own bar ends it, with nothing to tell", async () => {
  await begun();
  track.onended!();
  expect(ended.mock.calls).toEqual([[undefined]]);
});

test("a connection that breaks, and a room that turns it away, are told", async () => {
  await begun();
  socket.onclose();
  expect(ended).toHaveBeenLastCalledWith("追加の入力が切れました。");
  await new Extra("r", "shared", { began, ended }).start();
  socket.onmessage({ data: JSON.stringify({ type: "error", error: { message: "だめ" } }) });
  expect(ended).toHaveBeenLastCalledWith("追加の入力を始められません: だめ");
});

test("the person may turn it away without being told of it, and the system may not", async () => {
  openExtra.mockRejectedValueOnce(new DOMException("Permission denied by user", "NotAllowedError"));
  await new Extra("r", "shared", { began, ended }).start();
  expect(ended).toHaveBeenLastCalledWith(undefined);
  openExtra.mockRejectedValueOnce(new DOMException("Permission denied by system", "NotAllowedError"));
  await new Extra("r", "shared", { began, ended }).start();
  expect(ended.mock.lastCall![0]).toContain("OS の設定");
});

test("a sharing asked for too long after the click is to be chosen again", async () => {
  openExtra.mockRejectedValueOnce(new DOMException("requires transient activation", "InvalidStateError"));
  await new Extra("r", "shared", { began, ended }).start();
  expect(ended.mock.lastCall![0]).toContain("もう一度選んでください");
});

test("a device that cannot be used, and one that is unplugged, are told", async () => {
  openExtra.mockRejectedValueOnce(new DOMException("no such device", "NotFoundError"));
  await new Extra("r", "blackhole", { began, ended }).start();
  expect(openExtra).toHaveBeenLastCalledWith("blackhole");
  expect(ended).toHaveBeenLastCalledWith("追加の入力を始められません: no such device");
  await new Extra("r", "blackhole", { began, ended }).start();
  track.onended!();
  expect(ended).toHaveBeenLastCalledWith("追加の入力が切れました。");
});

test("a conversation over while the person is being asked lets go of what they then share", async () => {
  let share: (of: typeof stream) => void = () => {};
  openExtra.mockReturnValueOnce(new Promise((resolve) => (share = resolve)));
  const extra = new Extra("r", "shared", { began, ended });
  const starting = extra.start();
  extra.stop();
  share(stream);
  await starting;
  expect(track.stop).toHaveBeenCalled();
  expect(ended).toHaveBeenCalledTimes(1);
  expect(socket.sent).toEqual([]);
});
