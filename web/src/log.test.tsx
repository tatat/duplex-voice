// The log's lines that are not words said: what the expert wrote in the chat, and the files attached.

import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import { Log } from "./components/Log";
import type { Turn } from "./conversation";

const file = (name: string, mime: string, by: string) => ({ id: name, name, mime, size: 2048, by, url: `files/room/${name}` });

test("what is written in the chat is drawn as Markdown, and none of its HTML is the page's", () => {
  const turns: Turn[] = [{
    key: 1, kind: "note",
    text: "| a | b |\n|---|---|\n| 1 | 2 |\n\n[docs](https://example.com) ![x](https://example.com/x.png?said=secret) <script>alert(1)</script> <img src=x onerror=alert(1)>",
  }];
  const drawn = renderToStaticMarkup(<Log turns={turns} doings={[]} />);
  expect(drawn).toContain("<table>");
  expect(drawn).toContain('<a href="https://example.com" target="_blank" rel="noreferrer">docs</a>');
  expect(drawn).not.toContain("<script");
  expect(drawn).not.toContain("<img");
});

test("a picture attached is shown, and any other file is a name to take it by", () => {
  const turns: Turn[] = [
    { key: 1, kind: "file", text: "plot.png", file: file("plot.png", "image/png", "") },
    { key: 2, kind: "file", text: "page.svg", name: "たろう", theirs: true, file: file("page.svg", "image/svg+xml", "たろう") },
  ];
  const drawn = renderToStaticMarkup(<Log turns={turns} doings={[]} />);
  expect(drawn).toContain('<img src="files/room/plot.png" alt="plot.png"');
  expect(drawn).toContain('<button type="button" class="picture" aria-label="plot.png を拡大">');
  expect(drawn).not.toContain("<dialog");
  expect(drawn).not.toContain('<img src="files/room/page.svg"');
  expect(drawn).toContain('<a href="files/room/page.svg" download="page.svg">page.svg</a>');
  // (One kept apart from the server is drawn the same: where it is read as of now is asked when it is opened.)
  const apart: Turn[] = [{ key: 1, kind: "file", text: "plot.png", file: { ...file("plot.png", "image/png", ""), url: "https://bucket.example/kept/room/plot.png?signed" } }];
  const there = renderToStaticMarkup(<Log turns={apart} doings={[]} link={async () => "https://bucket.example/new"} />);
  expect(there).toContain('<img src="https://bucket.example/kept/room/plot.png?signed" alt="plot.png"');
  expect(drawn).toContain("2.0 KB");
  expect(drawn).toContain('class="turn file user theirs" data-name="たろう"');
});

test("somebody else's words are set apart from one's own, and have their name over them", () => {
  const drawn = renderToStaticMarkup(<Log doings={[]} turns={[
    { key: 1, kind: "user", text: "mine", name: "はなこ", theirs: false },
    { key: 2, kind: "user", text: "not mine", name: "たろう", theirs: true },
    { key: 3, kind: "summary", text: "before", name: "ここまでの話" },
  ]} />);
  expect(drawn).toContain('<div class="turn user"><span>mine');
  expect(drawn).toContain('<div class="turn user theirs" data-name="たろう"><span>not mine');
  expect(drawn).toContain('<div class="turn summary" data-name="ここまでの話">');
});
