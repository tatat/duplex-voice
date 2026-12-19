// What was said, the latest at the bottom and in sight; and between the lines, small and faint, what went on behind
// the voice: a line for each answer, which opens to show all of it.

import { useEffect, useMemo, useRef, useState } from "react";
import type { Doing, Turn } from "../conversation";

function Line({ turn }: { turn: Turn }) {
  return (
    <div className={`turn ${turn.kind}`} data-name={turn.name}>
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
    if ("turn" in one && one.turn.kind !== "assistant") {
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

export function Log({ turns, doings, empty }: { turns: Turn[]; doings: Doing[]; empty?: string }) {
  const log = useRef<HTMLElement>(null);
  const latest = useRef(true); // whether the latest is in sight: then it is kept there
  // Which lines are open: all or none, but for those the person has opened or closed since saying which.
  const [all, setAll] = useState(false);
  const [each, setEach] = useState<ReadonlyMap<number, boolean>>(new Map());
  const lines = useMemo(() => stretches(turns, doings), [turns, doings]);
  const folds = lines.filter((line): line is Stretch => "answers" in line && opens(line));
  const isOpen = (stretch: Stretch) => each.get(stretch.key) ?? all;
  const every = folds.length > 0 && folds.every(isOpen);
  const settle = () => {
    if (log.current && latest.current) log.current.scrollTop = log.current.scrollHeight;
  };
  useEffect(settle, [lines, all, each]);
  useEffect(() => {
    const resized = new ResizeObserver(settle); // the column made narrower is longer
    resized.observe(log.current!);
    return () => resized.disconnect();
  }, []);
  return (
    <>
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
        id="log" className="log" aria-live="polite" ref={log}
        onScroll={(event) => {
          const at = event.currentTarget;
          latest.current = at.scrollHeight - at.scrollTop - at.clientHeight < 40;
        }}
      >
        {!lines.length && empty && <p className="empty">{empty}</p>}
        {lines.map((line) => "answers" in line
          ? [
            <Behind key={`b${line.key}`} stretch={line} open={isOpen(line)} toggle={(open) => setEach(new Map(each).set(line.key, open))} />,
            ...line.answers.map((turn) => <Line key={turn.key} turn={turn} />),
          ]
          : <Line key={line.key} turn={line} />)}
      </section>
    </>
  );
}
