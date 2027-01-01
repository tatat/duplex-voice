// The bar in a conversation: whether this page is muted, and what a narrow window puts away. (As it is
// marked up: what is seen at which width is the style sheet's.)

import { renderToStaticMarkup } from "react-dom/server";
import { expect, test, vi } from "vitest";
import { Bar } from "./components/Bar";
import type { Conversation, View } from "./conversation";

vi.stubGlobal("location", { origin: "http://x", pathname: "/" }); // (the room's link is made of it)

function drawn(view: { muted?: boolean; state?: View["state"]; gate?: boolean; extra?: string; extraMuted?: boolean; mics?: View["mics"]; used?: View["used"]; outputs?: View["outputs"]; output?: string; inRoom?: boolean }) {
  const { muted = false, state = "idle", gate = false, extra = "", extraMuted = false, mics = [], used = { id: "", group: "" }, outputs = [], output = "", inRoom = true } = view;
  const all = { setup: { label: "x", inRoom, gate: "ずんだもん", signed: "" }, settings: { gate }, mics, using: "", used, inCall: true, timing: "", muted, state, extra, extraMuted, outputs, output };
  return renderToStaticMarkup(<Bar c={{ room: "r", mic: "" } as unknown as Conversation} view={all as unknown as View} />);
}

test("muted is said by the button and beside the state", () => {
  expect(drawn({})).toContain('aria-label="ミュート" aria-pressed="false"');
  expect(drawn({})).not.toContain("ミュート中");
  const speaking = drawn({ muted: true, state: "speaking" });
  expect(speaking).toContain('aria-label="ミュート" aria-pressed="true"');
  expect(speaking).toMatch(/ミュート中.*話しています/);
  expect(drawn({ muted: true })).not.toContain("どうぞ");
});

test("the button for the rest says that the meeting mode is on, which a narrow window does not show", () => {
  expect(drawn({ gate: true })).toContain('aria-label="そのほかの設定（会議モード中）"');
  expect(drawn({})).toContain('aria-label="そのほかの設定"');
});

test("a second input is any device but the microphone, or the shared sound where this page's own can be kept out of it", () => {
  const mics = [["default", "Default - Mic", "1"], ["communications", "Communications - Mic", "1"], ["m", "Mic", "1"], ["b", "USB", "2"], ["d", "USB", "3"]].map(([id, label, group]) => ({ id: id!, label: label!, group: group! }));
  const choice = (view: Parameters<typeof drawn>[0]) => drawn({ mics, used: { id: "default", group: "1" }, ...view }).match(/<select[^>]*id="extra-call".*?<\/select>/)![0];
  const values = (html: string) => [...html.matchAll(/value="([^"]*)"/g)].map(([, value]) => value);
  expect(values(choice({}))).toEqual(["", "b", "d"]);
  expect(values(choice({ used: { id: "communications", group: "1" } }))).toEqual(["", "b", "d"]);
  expect(values(choice({ used: { id: "b", group: "2" } }))).toEqual(["", "m", "d"]); // (two of one name are two)
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia: () => {}, getSupportedConstraints: () => ({ restrictOwnAudio: true }) } });
  expect(values(choice({}))).toEqual(["", "shared", "b", "d"]);
  expect(choice({})).not.toContain("disabled");
  expect(choice({ state: "connecting" })).toContain("disabled"); // there is no room to bring it into yet
  expect(choice({ extra: "b" })).toMatch(/value="b" selected/);
  vi.stubGlobal("navigator", undefined);
});

test("a second input has a mute of its own, while there is one", () => {
  expect(drawn({})).not.toContain("mute-extra");
  expect(drawn({ extra: "shared", muted: true })).toContain('aria-label="追加の入力をミュート" aria-pressed="false"');
  expect(drawn({ extra: "shared", extraMuted: true })).toMatch(/aria-label="ミュート" aria-pressed="false"/);
});

test("a call is given this end through any output but the one in use and those heard here; and a mute says it is still heard", () => {
  const listed = (all: string[][]) => all.map(([id, label, group]) => ({ id: id!, label: label!, group: group! }));
  const mics = listed([["m", "Mic", "1"], ["bi", "BlackHole", "2"], ["h", "Headset", "3"]]);
  const outputs = listed([["default", "Default - Speakers", "9"], ["s", "Speakers", "9"], ["bo", "BlackHole", "2"], ["ho", "Headset", "3"]]);
  const view = { mics, outputs, used: { id: "m", group: "1" } };
  const values = (id: string, more: Parameters<typeof drawn>[0]) =>
    [...(drawn({ ...view, ...more }).match(new RegExp(`<select[^>]*id="${id}".*?</select>`))?.[0] ?? "").matchAll(/value="([^"]*)"/g)].map(([, value]) => value);
  expect(values("output-call", {})).toEqual(["", "bo", "ho"]);
  expect(values("output-call", { used: { id: "h", group: "3" } })).toEqual(["", "bo"]);
  expect(values("output-call", { extra: "bi" })).toEqual(["", "ho"]);
  expect(values("extra-call", {})).toEqual(["", "bi", "h"]);
  expect(values("extra-call", { output: "bo" })).toEqual(["", "h"]);
  expect(values("output-call", { outputs: [] })).toEqual([]);
  expect(drawn({ ...view, output: "bo", muted: true })).toContain("ミュート中（通話には出力）");
  expect(drawn({ ...view, output: "bo", muted: true, inRoom: false })).not.toContain("通話には出力"); // (chosen, but not where it is done)
  expect(drawn({ ...view, muted: true })).not.toContain("通話には出力");
});
