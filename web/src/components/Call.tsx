// In the conversation: talk and listen. Only the meeting mode can be changed here (on the bar).
// The room takes most of the screen, with who is in it over its corner; what is said runs down the side.

import { useEffect, useRef } from "react";
import type { Conversation, Doing, View } from "../conversation";
import { Log } from "./Log";
import { People } from "./People";

// The room is drawn by hand, at every frame (room/scene.ts): this only gives it somewhere to be.
function Room({ c }: { c: Conversation }) {
  const room = useRef<HTMLDivElement>(null);
  useEffect(() => {
    c.scene.mount(room.current!);
    return () => c.scene.unmount();
  }, [c]);
  return <div id="room" className="room" ref={room} />;
}

// What goes on behind the voice.
function Activity({ doings, busy }: { doings: Doing[]; busy: string }) {
  const list = useRef<HTMLOListElement>(null);
  const last = doings.at(-1);
  useEffect(() => {
    if (list.current) list.current.scrollTop = list.current.scrollHeight;
  }, [doings.length, last?.text]);
  return (
    <details id="activity" className="behind" hidden={!doings.length} open>
      <summary>裏の動き <span id="busy">{busy}</span></summary>
      <ol ref={list}>
        {doings.map((doing) => (
          <li key={doing.id} className={doing.busy ? "busy" : undefined}>
            <time>{doing.at}</time><span>{doing.text}</span><b>{doing.took}</b>
          </li>
        ))}
      </ol>
    </details>
  );
}

export function Call({ c, view }: { c: Conversation; view: View }) {
  return (
    <div id="call" className="screen">
      <div className="stage">
        <div id="peoplebar" className="peoplebar" hidden={!view.setup?.inRoom}>
          <People id="people" members={view.members} floor={view.floor} me={view.me} mutes={view.mutes} />
          <span className="hint">● いま聞かれている人</span>
        </div>
        <Room c={c} />
      </div>
      <div className="side">
        <Log turns={view.turns} empty="話しかけてください。イヤホンの利用をおすすめします。" />
        <Activity doings={view.doings} busy={view.busy} />
      </div>
    </div>
  );
}
