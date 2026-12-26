// What was said, the latest at the bottom and in sight; and between the lines, small and faint, what went on behind
// the voice: a line for each answer, which opens to show all of it.

import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Doing, Turn } from "../conversation";

const PICTURES = ["image/png", "image/jpeg", "image/gif", "image/webp"]; // what the server gives out to be shown (files.py)

function size(bytes: number): string {
  return bytes < 1024 ? `${bytes} B` : bytes < 1024 * 1024 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

// What the expert wrote in the chat: Markdown, drawn as such (no HTML of its own is; a link opens beside the
// conversation). No picture is drawn from it: a picture is fetched as soon as it is drawn, from wherever its address
// says, and what the expert writes may be led by what it read (a file, a page found on the web).
function Note({ text }: { text: string }) {
  return (
    <div className="turn note">
      <Markdown remarkPlugins={[remarkGfm]} disallowedElements={["img"]} components={{ a: ({ node: _, ...link }) => <a {...link} target="_blank" rel="noreferrer" /> }}>
        {text}
      </Markdown>
    </div>
  );
}

/** Where a file is read as of now (Conversation.link), for the log of a conversation that is going on. */
type Link = (id: string, name?: string) => Promise<string>;
const Links = createContext<Link | undefined>(undefined);

// (Opened as it is put on the page, and not at each drawing after: one closing is not open, and is still there.)
const show = (dialog: HTMLDialogElement | null) => {
  if (dialog && !dialog.open) dialog.showModal();
};

/** The name over a line: whose it is, but for this page's own; or what a summary is of. */
const label = (turn: Turn) => (turn.theirs || turn.kind === "summary" ? turn.name : undefined);

// A file attached: a picture is shown, anything else is a name to take it by. A picture shown opens large over the
// page, and closes on a click anywhere, or with Escape.
//
// A file kept apart from the server (S3) is read at an address that came with it and lasts an hour at most. So such
// a file is taken by its name at an address asked for at that moment: a picture in a tab of its own, anything else
// as a file without leaving the page. A picture that could not be shown, small or large, is asked for again in the
// same way.
function Attached({ turn }: { turn: Turn }) {
  const file = turn.file!;
  const link = useContext(Links);
  const picture = PICTURES.includes(file.mime);
  const [shown, setShown] = useState({ url: file.url, tries: 0 });
  const [large, setLarge] = useState(false);
  const apart = link != null && /^https?:/.test(file.url);
  const open = apart
    ? (event: React.MouseEvent) => {
      event.preventDefault();
      // (The tab is opened while the click is still the person's: after the answer, a browser may refuse it.)
      const tab = picture ? window.open("", "_blank") : null;
      if (tab) tab.opener = null;
      link(file.id, file.name).then(
        (url) => {
          if (tab) tab.location.replace(url);
          else if (picture) window.open(url, "_blank", "noopener");
          else {
            const frame = Object.assign(document.createElement("iframe"), { hidden: true, src: url });
            document.body.append(frame);
            setTimeout(() => frame.remove(), 60_000);
          }
        },
        () => tab?.close(),
      );
    }
    : undefined;
  // (Drawn anew for each address asked for: the same address may be answered twice. Asked for once at a time: the
  // picture small and the picture large fail on the same address.)
  const asking = useRef(false);
  const again = () => {
    if (!apart || asking.current || shown.tries >= 2) return;
    asking.current = true;
    void link(file.id).then((url) => setShown({ url, tries: shown.tries + 1 }), () => undefined).finally(() => (asking.current = false));
  };
  return (
    <div className={`turn file ${file.by ? "user" : "assistant"}${turn.theirs ? " theirs" : ""}`} data-name={label(turn)}>
      {picture && (
        <button type="button" className="picture" aria-label={`${file.name} を拡大`} onClick={() => setLarge(true)}>
          <img key={shown.tries} src={shown.url} alt={file.name} loading="lazy" onError={again} />
        </button>
      )}
      {large && (
        <dialog
          ref={show}
          aria-label={file.name} onClose={() => setLarge(false)} onClick={(event) => event.currentTarget.close()}
        >
          <button type="button" autoFocus>閉じる</button>
          <img key={shown.tries} src={shown.url} alt={file.name} onError={again} />
        </dialog>
      )}
      <a href={file.url} download={file.name} onClick={open}>{file.name}</a>
      <span className="size">{size(file.size)}</span>
    </div>
  );
}

// Whether a line is of the answer: what the voice said, what the expert wrote for it, a file the expert made.
const answers = (turn: Turn) => turn.kind === "assistant" || turn.kind === "note" || (turn.kind === "file" && !turn.file?.by);

function Line({ turn }: { turn: Turn }) {
  if (turn.kind === "note") return <Note text={turn.text} />;
  if (turn.kind === "file") return <Attached turn={turn} />;
  return (
    <div className={`turn ${turn.kind}${turn.theirs ? " theirs" : ""}`} data-name={label(turn)}>
      <span>{turn.text}</span>
      {turn.other != null && <span className="other">{turn.other}</span>}
    </div>
  );
}

/** What lies between one line that is not the voice's and the next: what went on, and what the voice said. */
interface Stretch {
  key: number;
  doings: Doing[];
  answers: Turn[];
}

// The lines and what went on, in the order they came (their numbers are from one count); what went on from one
// person's words to the next is put together over the answer to them, whether it came before the answer or during it.
function stretches(turns: Turn[], doings: Doing[]): (Turn | Stretch)[] {
  const all = [...turns.map((turn) => ({ at: turn.key, turn })), ...doings.map((doing) => ({ at: doing.id, doing }))].sort((a, b) => a.at - b.at);
  const out: (Turn | Stretch)[] = [];
  let open: Stretch | null = null;
  for (const one of all) {
    if ("turn" in one && !answers(one.turn)) {
      open = null;
      out.push(one.turn);
      continue;
    }
    if (!open) out.push((open = { key: one.at, doings: [], answers: [] }));
    if ("turn" in one) open.answers.push(one.turn);
    else open.doings.push(one.doing);
  }
  return out;
}

function Row({ doing }: { doing: Doing }) {
  return (
    <span className={doing.busy ? "row busy" : "row"}>
      <time>{doing.at}</time><span>{doing.text}</span><b>{doing.took}</b>
    </span>
  );
}

/** The answer of a stretch that says which models wrote it, or how long it was waited for. */
const told = (stretch: Stretch) => stretch.answers.find((turn) => turn.models != null || turn.wait != null);
/** Whether a stretch's line opens: there is more to it than the line says. */
const opens = (stretch: Stretch) => stretch.doings.length > 1 || (stretch.doings.length === 1 && told(stretch) != null);

// Over an answer: which models wrote it and how long it was waited for, and what went on; all of which opens.
// (Not read out as it changes: what takes a while counts its time ten times a second.)
function Behind({ stretch, open, toggle }: { stretch: Stretch; open: boolean; toggle: (open: boolean) => void }) {
  const answer = told(stretch);
  const busy = stretch.doings.findLast((doing) => doing.busy);
  const [first, ...rest] = stretch.doings;
  const about = [
    answer?.models,
    answer?.wait != null ? `待ち ${answer.wait.toFixed(1)} 秒` : undefined,
    busy ? `${busy.text} ${busy.took}` : first && rest.length ? `${first.text} ほか ${rest.length} 件` : first && [first.text, first.took].filter(Boolean).join(" "),
  ].filter(Boolean).join("・");
  if (!about) return null;
  if (!opens(stretch)) return <div className="behind" aria-live="off">{first ? <Row doing={first} /> : about}</div>;
  return (
    <details className="behind" aria-live="off" open={open} onToggle={(event) => event.currentTarget.open !== open && toggle(event.currentTarget.open)}>
      <summary className={busy ? "busy" : undefined}>{about}</summary>
      {stretch.doings.map((doing) => <Row key={doing.id} doing={doing} />)}
    </details>
  );
}

const NEAR = 40; // px from the end of the log that are still at its end

export function Log({ turns, doings, empty, link }: { turns: Turn[]; doings: Doing[]; empty?: string; link?: Link }) {
  const log = useRef<HTMLElement>(null);
  const latest = useRef(true); // whether the latest is in sight: then it is kept there
  // Scrolled back: the last line there was then. What has come since is told on the button that goes to the latest.
  const [left, setLeft] = useState<number | null>(null);
  const last = turns.at(-1)?.key ?? 0;
  const seen = useRef({ at: 0, last: 0 }); // where the log was when last looked at, and the last line while the latest was in sight
  // Which lines are open: all or none, but for those the person has opened or closed since saying which.
  const [all, setAll] = useState(false);
  const [each, setEach] = useState<ReadonlyMap<number, boolean>>(new Map());
  const lines = useMemo(() => stretches(turns, doings), [turns, doings]);
  const folds = lines.filter((line): line is Stretch => "doings" in line && opens(line));
  const isOpen = (stretch: Stretch) => each.get(stretch.key) ?? all;
  const every = folds.length > 0 && folds.every(isOpen);
  const settle = () => {
    const at = log.current;
    if (!at || !latest.current) return;
    // Scrolled back, and more has come before the browser told of the scrolling: it is not taken back to the end.
    if (at.scrollTop < seen.current.at - NEAR) return;
    at.scrollTop = at.scrollHeight;
  };
  // Whether the latest is in sight now: as the person scrolls, and as the log becomes longer or shorter by itself.
  const look = () => {
    const at = log.current!;
    latest.current = at.scrollHeight - at.scrollTop - at.clientHeight < NEAR;
    seen.current.at = at.scrollTop;
    if (latest.current) seen.current.last = last;
    const { last: before } = seen.current;
    setLeft((was) => (latest.current ? null : was ?? before));
  };
  useEffect(() => {
    settle();
    look();
  }, [lines, all, each]);
  const resize = useRef(() => {});
  resize.current = () => {
    settle();
    look();
  };
  useEffect(() => {
    const resized = new ResizeObserver(() => resize.current()); // the column made narrower is longer
    resized.observe(log.current!);
    return () => resized.disconnect();
  }, []);
  return (
    <Links.Provider value={link}>
      <div className="logbar" hidden={!folds.length}>
        <button
          type="button" aria-pressed={every}
          onClick={() => {
            setAll(!every);
            setEach(new Map());
          }}
        >
          {every ? "すべて閉じる" : "すべて開く"}
        </button>
      </div>
      <section
        id="log" className="log" aria-live="polite" aria-label="発言" tabIndex={0} ref={log}
        onScroll={look} onLoadCapture={() => resize.current()} // (a picture that has come makes the log longer)
      >
        {!lines.length && empty && <p className="empty">{empty}</p>}
        {lines.map((line) => "doings" in line
          ? [
            <Behind key={`b${line.key}`} stretch={line} open={isOpen(line)} toggle={(open) => setEach(new Map(each).set(line.key, open))} />,
            ...line.answers.map((turn) => <Line key={turn.key} turn={turn} />),
          ]
          : <Line key={line.key} turn={line} />)}
      </section>
      {left != null && (
        <div className="latest">
          <button
            type="button" className={last > left ? "fresh" : undefined}
            onClick={() => {
              log.current!.scrollTop = log.current!.scrollHeight;
              look();
              log.current?.focus({ preventScroll: true }); // (this button goes, and would take the focus with it)
            }}
          >
            {last > left ? "新しい発言へ" : "最新へ"} ↓
          </button>
        </div>
      )}
    </Links.Provider>
  );
}
