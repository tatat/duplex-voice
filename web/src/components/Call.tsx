// In the conversation: talk and listen. The meeting mode and the microphone can be changed here (on the bar).
// The room takes most of the screen, with who is in it over its corner; what is said runs down the side, as wide as
// the person makes it.

import { type CSSProperties, type KeyboardEvent, useEffect, useLayoutEffect, useRef, useState } from "react";
import type { Conversation, View } from "../conversation";
import { Log } from "./Log";
import { People } from "./People";

// The room is a page of its own in a frame, which is not React's to draw (stage.ts): this only gives it somewhere to be.
function Room({ c }: { c: Conversation }) {
  const room = useRef<HTMLDivElement>(null);
  useEffect(() => {
    c.scene.mount(room.current!);
    return () => c.scene.unmount();
  }, [c]);
  return <div id="room" className="room" ref={room} />;
}

const NARROWEST = 260; // of what is said, and of the room beside it, in px
const STEP = 24;

// The edge between the room and what is said: dragged (or moved with the arrow keys) to give one more of the width,
// which the page keeps. Twice clicked: as it was to begin with.
function Edge({ set }: { set: (width: number | null) => void }) {
  const edge = useRef<HTMLDivElement>(null);
  // How wide the column is drawn (which is the style sheet's to say, by the window), and how wide it may be.
  const [drawn, setDrawn] = useState({ now: NARROWEST, most: NARROWEST });
  useEffect(() => {
    const measured = new ResizeObserver(([side]) => setDrawn({
      now: Math.round(side!.contentRect.width), most: Math.max(window.innerWidth - NARROWEST, NARROWEST),
    }));
    measured.observe(edge.current!.parentElement!);
    return () => measured.disconnect();
  }, []);
  const fit = (to: number) => set(Math.round(Math.max(NARROWEST, Math.min(to, window.innerWidth - NARROWEST))));
  return (
    <div
      className="edge" role="separator" aria-orientation="vertical" aria-label="発言の欄の幅" tabIndex={0} ref={edge}
      aria-valuenow={drawn.now} aria-valuemin={NARROWEST} aria-valuemax={drawn.most} aria-valuetext={`${drawn.now} px`}
      onPointerDown={(event) => {
        event.preventDefault();
        event.currentTarget.setPointerCapture(event.pointerId);
      }}
      onPointerMove={(event) => {
        if (event.currentTarget.hasPointerCapture(event.pointerId)) fit(window.innerWidth - event.clientX);
      }}
      onDoubleClick={() => set(null)}
      onKeyDown={(event) => {
        if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
        event.preventDefault();
        fit(drawn.now + (event.key === "ArrowLeft" ? STEP : -STEP));
      }}
    />
  );
}

const LONGEST = 4000; // characters at a time: the server takes no more (room/session.py)

// Where the person writes to the voice, and attaches files. Enter sends (not the one that settles a conversion of the
// input method's), Shift+Enter begins a new line. What could not be sent stays written.
export function Compose({ c, view }: { c: Conversation; view: View }) {
  const [text, setText] = useState("");
  const field = useRef<HTMLTextAreaElement>(null);
  const fit = () => { // as tall as what is written, up to what the style sheet allows
    const { style } = field.current!;
    style.height = "auto";
    style.height = `${field.current!.scrollHeight + field.current!.offsetHeight - field.current!.clientHeight}px`;
  };
  useLayoutEffect(fit, [text]);
  useEffect(() => { // and the lines are broken elsewhere when it is made wider or narrower
    let width = 0;
    const resized = new ResizeObserver(([one]) => {
      if (one!.contentRect.width === width) return; // (its height is this one's own doing)
      width = one!.contentRect.width;
      fit();
    });
    resized.observe(field.current!);
    return () => resized.disconnect();
  }, []);
  const send = () => {
    if (text.trim() && c.write(text.trim())) setText("");
  };
  const key = (event: KeyboardEvent) => {
    // (Safari ends the conversion before it tells of the key: the key's code, 229, still says it was the input method's.)
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    send();
  };
  return (
    <form className="compose" onSubmit={(event) => { event.preventDefault(); send(); }}>
      <textarea
        id="write" ref={field} rows={1} maxLength={LONGEST} aria-label="メッセージ" placeholder="メッセージを書く"
        value={text} onChange={(event) => setText(event.target.value)} onKeyDown={key}
      />
      <div className="row">
        {view.setup?.files && (
          <label className="pick">
            ファイルを添付
            <input
              type="file" multiple
              onChange={(event) => {
                c.attach(event.target.files ?? []);
                event.target.value = ""; // the same file may be attached again
              }}
            />
          </label>
        )}
        {view.sending > 0 && <span className="sending">{view.sending} 件を送信中…</span>}
        <button type="submit" disabled={!text.trim()}>送信</button>
      </div>
    </form>
  );
}

export function Call({ c, view }: { c: Conversation; view: View }) {
  const [width, setWidth] = useState<number | null>(() => Number(localStorage.side) || null);
  const set = (to: number | null) => {
    setWidth(to);
    if (to) localStorage.side = String(to);
    else localStorage.removeItem("side");
  };
  return (
    <div id="call" className="screen">
      <div className="stage">
        <div id="peoplebar" className="peoplebar" hidden={!view.setup?.inRoom}>
          <People
            id="people" members={view.members} floor={view.floor} me={view.me} mutes={view.mutes}
            voices={{ ids: view.ids, numbers: view.voices, mine: view.mine, hushed: view.hushed, hush: (id, on) => c.hush(id, on) }}
          />
          <span className="hint">● いま聞かれている人</span>
        </div>
        <Room c={c} />
      </div>
      <div className="side" style={width ? ({ "--side": `${width}px` } as CSSProperties) : undefined}>
        <Edge set={set} />
        <Log turns={view.turns} doings={view.doings} link={c.link} empty="話しかけるか、下の欄に書いてください。イヤホンの利用をおすすめします。" />
        <Compose c={c} view={view} />
      </div>
    </div>
  );
}
