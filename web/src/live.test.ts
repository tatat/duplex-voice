// Whose words a line of the log is said to be, as the room tells them.

import { expect, test, vi } from "vitest";
import type { Conversation, Setup, Turn } from "./conversation";
import type { LiveEvent } from "./protocol";

vi.stubGlobal("fetch", async () => new Response(null, { status: 404 })); // (runtime.json, asked for as the page opens)
vi.stubGlobal("location", { search: "" });
const { Live } = await import("./engines/live");

function room(me: string) {
  const turns: Turn[] = [];
  const c = {
    addTurn: (kind: Turn["kind"], text = "", more: Partial<Turn> = {}) => turns.push({ key: turns.length + 1, kind, text, ...more }),
    patchTurn: (key: number, patch: Partial<Turn>) => void Object.assign(turns[key - 1]!, patch),
    setState: () => {},
    scene: { heard: () => {} },
  };
  const live = new Live(c as unknown as Conversation, {} as Setup) as unknown as { me: string; event(event: LiveEvent): void };
  live.me = me;
  return { turns, live, whose: () => turns.map(({ text, theirs }) => `${text}: ${theirs ? "theirs" : "mine"}`) };
}

test("words are this page's own by the name the room calls it, and where no name is told", () => {
  const { live, whose } = room("a");
  live.event({ type: "session.input_transcript.delta", delta: "alone", turn: 1 });
  live.event({ type: "session.input_transcript.delta", delta: "one", turn: 2, name: "a" });
  live.event({ type: "session.input_transcript.delta", delta: "two", turn: 3, name: "b" });
  expect(whose()).toEqual(["alone: mine", "one: mine", "two: theirs"]);
});

test("words said before this page came in stay whose they were when more is told of them", () => {
  const { live, turns, whose } = room("a");
  live.event({ type: "room.history", earlier: false, turns: [{ role: "user", text: "before", name: "b", id: 7 }] });
  live.event({ type: "session.input_transcript.other", turn: 7, text: "be four", same: false });
  expect(whose()).toEqual(["before: theirs"]);
  expect(turns[0]).toMatchObject({ name: "b", other: "Transcribe: be four" });
});
