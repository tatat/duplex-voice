import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { Compose } from "./components/Call";
import type { Conversation, View } from "./conversation";

const drawn = (files: boolean, sending = 0) =>
  renderToStaticMarkup(<Compose c={{} as Conversation} view={{ setup: { files }, sending } as unknown as View} />);

test("files are attached only where the server keeps them", () => {
  expect(drawn(true)).toContain('type="file"');
  expect(drawn(false)).not.toContain('type="file"');
});

test("nothing written cannot be sent, and the files being sent are counted", () => {
  expect(drawn(true)).toMatch(/<button[^>]*aria-label="送信"[^>]*disabled/);
  expect(drawn(true)).not.toContain("送信中");
  expect(drawn(true, 2)).toContain("2 件を送信中…");
});
