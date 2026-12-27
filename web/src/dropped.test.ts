import { expect, test } from "vitest";
import { carries, dropped } from "./dropped";

const item = (name: string, isDirectory = false) => ({ kind: "file", getAsFile: () => (isDirectory ? null : new File(["x"], name)), webkitGetAsEntry: () => ({ isDirectory, name }) });

test("files dragged are told from words", () => {
  expect(carries({ types: ["Files"] } as unknown as DataTransfer)).toBe(true);
  expect(carries({ types: ["text/plain"] } as unknown as DataTransfer)).toBe(false);
  expect(carries(null)).toBe(false);
});

test("folders are told from the files dropped with them, and words are left out", () => {
  const items = [item("a.txt"), item("photos", true), { kind: "string", getAsFile: () => null }, item("b.png")];
  const { files, folders } = dropped({ items } as unknown as DataTransfer);
  expect(files.map((file) => file.name)).toEqual(["a.txt", "b.png"]);
  expect(folders).toEqual(["photos"]);
});
