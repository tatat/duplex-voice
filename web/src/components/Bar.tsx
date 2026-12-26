// The bar every screen shares. In a conversation it also says how it is going, and ends it.

import { useEffect, useRef } from "react";
import type { Conversation, StateName, View } from "../conversation";
import { CopyLink } from "./CopyLink";

const STATES: Record<StateName, string> = {
  off: "止まっています", connecting: "つないでいます", idle: "どうぞ", hearing: "聞いています", thinking: "考えています", speaking: "話しています",
};

// How loud the microphone is, as a few bars beside the state. Told at every frame of the microphone, so the bars
// are set by hand, not drawn again.
const LEVEL = [0.55, 0.85, 1, 0.75, 0.5];

function Meter({ c }: { c: Conversation }) {
  const meter = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    c.onLevel = (peak) => {
      const loud = Math.min(1, Math.sqrt(peak) * 1.4);
      [...(meter.current?.children ?? [])].forEach((bar, i) => {
        (bar as HTMLElement).style.height = `${Math.max(3, Math.round(14 * loud * LEVEL[i]!))}px`;
      });
    };
    return () => {
      c.onLevel = () => {};
    };
  }, [c]);
  return <span id="meter" className="level" aria-hidden="true" ref={meter}><i /><i /><i /><i /><i /></span>;
}

export function Bar({ c, view }: { c: Conversation; view: View }) {
  const { setup, settings, mics, using } = view;
  // (The browser's own microphone is whichever it gives: said by name, once there is one.)
  const own = using && !c.mic ? `既定のマイク（${using}）` : "既定のマイク";
  return (
    <header className="bar">
      <h1>Duplex Voice</h1>
      <span id="engine" className="engine">{setup?.label}</span>
      <span id="where" className="engine" hidden={!setup?.inRoom}>
        部屋 <code className="room-id">{c.room}</code> <CopyLink room={c.room} />
      </span>
      <span id="state" className="state incall" data-state={view.state}>
        <Meter c={c} />
        {/* That it is muted is always shown; speaking, thinking and connecting are shown beside it. */}
        {view.muted && <span className="muted">ミュート中</span>}
        {!(view.muted && (view.state === "idle" || view.state === "hearing")) && <span id="state-text">{STATES[view.state]}</span>}
      </span>
      <span id="timing" className="timing incall">{view.timing}</span>
      <span className="spacer" />
      <select id="mic-call" className="mic incall" aria-label="マイク" title={c.mic ? using : own} value={c.mic} onChange={(event) => c.choose({ mic: event.target.value })}>
        <option value="">{own}</option>
        {mics.map((mic) => <option key={mic.id} value={mic.id}>{mic.label}</option>)}
      </select>
      <label className="toggle incall" id="mute-row" title="マイクの音を、ほかの人にも AI にも送らない">
        <input type="checkbox" id="mute" checked={view.muted} onChange={(event) => c.mute(event.target.checked)} />
        <span className="switch" />
        ミュート
      </label>
      <label className="toggle incall" id="gate-call-row" hidden={!setup?.gate} title={setup?.gate ? `「${setup.gate}」と呼ばれたときだけ答える` : ""}>
        <input type="checkbox" id="gate-call" checked={settings.gate} onChange={(event) => c.choose({ gate: event.target.checked })} />
        <span className="switch" />
        会議モード
      </label>
      <button id="end" className="end incall" type="button" onClick={() => c.end()}>会話を終える</button>
      <span id="account" className="account" hidden={!setup?.signed}>
        <b id="account-name">{setup?.signed}</b>
        <button id="logout" className="link" type="button" onClick={() => void c.logout()}>ログアウト</button>
      </span>
    </header>
  );
}
