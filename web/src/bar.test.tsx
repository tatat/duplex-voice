// The bar in a conversation: whether this page is muted, and what a narrow window puts away. (As it is
// marked up: what is seen at which width is the style sheet's.)

import { renderToStaticMarkup } from "react-dom/server";
import { expect, test, vi } from "vitest";
import { Bar } from "./components/Bar";
import type { Conversation, View } from "./conversation";

vi.stubGlobal("location", { origin: "http://x", pathname: "/" }); // (the room's link is made of it)

function drawn(view: { muted?: boolean; state?: View["state"]; gate?: boolean; call?: View["call"] }) {
  const { muted = false, state = "idle", gate = false, call = "off" } = view;
  const all = { setup: { label: "x", inRoom: true, gate: "ずんだもん", signed: "" }, settings: { gate }, mics: [], using: "", inCall: true, timing: "", muted, state, call };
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

test("the sound of a call is offered only where this page's own can be kept out of it, and once the room is there", () => {
  expect(drawn({})).not.toContain("call-sound");
  vi.stubGlobal("navigator", { mediaDevices: { getDisplayMedia: () => {}, getSupportedConstraints: () => ({ restrictOwnAudio: true }) } });
  const box = (html: string) => html.match(/<input[^>]*id="call-sound"[^>]*>/)?.[0];
  expect(box(drawn({}))).not.toMatch(/disabled|checked/);
  expect(box(drawn({ state: "connecting" }))).toContain("disabled");
  expect(box(drawn({ call: "on" }))).toContain("checked");
  vi.unstubAllGlobals();
});
