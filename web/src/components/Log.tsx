// What was said, the latest at the bottom and in sight.

import { useEffect, useRef } from "react";
import type { Turn } from "../conversation";

function Line({ turn }: { turn: Turn }) {
  const meta = turn.models != null || turn.wait != null;
  return (
    <div className={`turn ${turn.kind}${turn.tentative ? " tentative" : ""}`} data-name={turn.name}>
      <span>{turn.text}</span>
      {turn.other != null && <span className="other">{turn.other}</span>}
      {meta && (
        <span className="meta">
          <span className={turn.models?.includes("opus") ? "opus" : undefined}>{turn.models}</span>
          {turn.wait != null ? ` ・ 待ち ${turn.wait.toFixed(1)} 秒` : ""}
        </span>
      )}
    </div>
  );
}

export function Log({ turns, empty }: { turns: Turn[]; empty?: string }) {
  const log = useRef<HTMLElement>(null);
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [turns]);
  return (
    <section id="log" className="log" aria-live="polite" ref={log}>
      {!turns.length && empty && <p className="empty">{empty}</p>}
      {turns.map((turn) => <Line key={turn.key} turn={turn} />)}
    </section>
  );
}
