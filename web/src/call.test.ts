// The sound of a call on its way into the room: when it is sent, and how it ends.

import { beforeEach, expect, test, vi } from "vitest";

const track = { stop: vi.fn(), onended: null as (() => void) | null };
const stream = { getTracks: () => [track], getAudioTracks: () => [track] };
const context = { close: vi.fn() };
const openCall = vi.fn(async () => stream);
let heard: (pcm: ArrayBuffer) => void = () => {};
vi.mock("./audio", () => ({
  openCall: () => openCall(),
  openFrames: async (_: unknown, on: typeof heard) => ((heard = on), context),
}));
vi.mock("./opus", () => ({ openPacker: async () => null }));
const socket = { readyState: 1, sent: [] as unknown[], send(data: unknown) { this.sent.push(data); }, close: vi.fn() } as any;
vi.mock("./direct", () => ({ roomSocket: async () => socket }));

const { Call } = await import("./call");
const began = vi.fn(), ended = vi.fn();
const frame = new ArrayBuffer(960);

beforeEach(() => {
  vi.clearAllMocks();
  socket.sent = [];
  track.onended = null;
});

async function begun() {
  const call = new Call("r", { began, ended });
  await call.start();
  socket.onopen();
  heard(frame); // before the room has let it in
  expect(socket.sent.map((one: string) => JSON.parse(one))).toEqual([{ type: "start", room: "r", call: true }]);
  socket.onmessage({ data: JSON.stringify({ type: "session.started", id: "x" }) });
  return call;
}

test("it is sent once the room has said who it is, and ends when the person says so", async () => {
  const call = await begun();
  expect(began).toHaveBeenCalledWith("x");
  heard(frame);
  expect(socket.sent[1]).toBe(frame);
  call.stop();
  call.stop();
  expect(JSON.parse(socket.sent[2])).toEqual({ type: "session.close" });
  expect(ended.mock.calls).toEqual([[undefined]]);
  expect(track.stop).toHaveBeenCalled();
  expect(context.close).toHaveBeenCalled();
  expect(socket.close).toHaveBeenCalled();
});

test("sharing stopped from the browser's own bar ends it, with nothing to tell", async () => {
  await begun();
  track.onended!();
  expect(ended.mock.calls).toEqual([[undefined]]);
});

test("a connection that breaks, and a room that turns it away, are told", async () => {
  await begun();
  socket.onclose();
  expect(ended).toHaveBeenLastCalledWith("通話の音の入力が切れました。");
  await new Call("r", { began, ended }).start();
  socket.onmessage({ data: JSON.stringify({ type: "error", error: { message: "だめ" } }) });
  expect(ended).toHaveBeenLastCalledWith("通話の音を入力できません: だめ");
});

test("the person may turn it away without being told of it, and the system may not", async () => {
  openCall.mockRejectedValueOnce(new DOMException("Permission denied by user", "NotAllowedError"));
  await new Call("r", { began, ended }).start();
  expect(ended).toHaveBeenLastCalledWith(undefined);
  openCall.mockRejectedValueOnce(new DOMException("Permission denied by system", "NotAllowedError"));
  await new Call("r", { began, ended }).start();
  expect(ended.mock.lastCall![0]).toContain("OS の設定");
});

test("a conversation over while the person is being asked lets go of what they then share", async () => {
  let share: (of: typeof stream) => void = () => {};
  openCall.mockReturnValueOnce(new Promise((resolve) => (share = resolve)));
  const call = new Call("r", { began, ended });
  const starting = call.start();
  call.stop();
  share(stream);
  await starting;
  expect(track.stop).toHaveBeenCalled();
  expect(ended).toHaveBeenCalledTimes(1);
  expect(socket.sent).toEqual([]);
});
