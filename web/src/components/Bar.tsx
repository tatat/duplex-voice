// The bar every screen shares. In a conversation it also says how it is going, and ends it.

import { useEffect, useRef, useState } from "react";
import { ALIASES, canShare, isLoop, isSame, SHARED } from "../audio";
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

function MicIcon({ off }: { off: boolean }) {
  return (
    <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
      {off && <path d="M4 3l16 18" />}
    </svg>
  );
}

// M mutes and unmutes, but where a key is something written or chosen.
function useMuteKey({ c, view }: { c: Conversation; view: View }) {
  const { inCall, muted } = view;
  useEffect(() => {
    if (!inCall) return;
    const key = (event: KeyboardEvent) => {
      if (event.key.toLowerCase() !== "m" || event.repeat || event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return;
      if ((event.target as Element).closest("input, textarea, select, dialog")) return;
      c.mute(!muted);
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [c, inCall, muted]);
}

export function Bar({ c, view }: { c: Conversation; view: View }) {
  const { setup, settings, mics, using, used, outputs } = view;
  // In a narrow window, what is seldom changed in a conversation ("extra") is shown only when asked for.
  const [more, setMore] = useState(false);
  useEffect(() => setMore(false), [view.inCall]);
  useMuteKey({ c, view });
  // (The browser's own microphone is whichever it gives: said by name, once there is one.)
  const own = using && !c.mic ? `既定のマイク（${using}）` : "既定のマイク";
  // What the microphone is not already (an alias stands for one of the others).
  const given = setup?.inRoom && outputs.find((one) => one.id === view.output);
  const others = mics.filter((mic) => mic.id === view.extra || (!ALIASES.includes(mic.id) && !isSame(mic, used) && !(given && isLoop(mic, given))));
  // What a call can be given this end through: not where the voice is played already, nor what is heard here.
  const heard = [used, mics.find((mic) => mic.id === view.extra), outputs.find((one) => one.id === "default")];
  const ways = outputs.filter((one) => one.id === view.output || (!ALIASES.includes(one.id) && !heard.some((input) => isLoop(one, input))));
  return (
    <header className={more ? "bar more-open" : "bar"}>
      <h1>Duplex Voice</h1>
      <span id="engine" className="engine">{setup?.label}</span>
      {/* Before all that it shows, so that the Tab key goes from it into that. (Where it is seen is the style sheet's.) */}
      <button
        id="more" className="more-button incall" type="button" aria-expanded={more}
        aria-label={setup?.gate && settings.gate ? "そのほかの設定（会議モード中）" : "そのほかの設定"} onClick={() => setMore(!more)}
      >
        …{setup?.gate && settings.gate && <i />}
      </button>
      <span id="where" className="engine extra" hidden={!setup?.inRoom}>
        部屋 <code className="room-id">{c.room}</code> <CopyLink room={c.room} />
      </span>
      <span id="state" className="state incall" data-state={view.state}>
        <Meter c={c} />
        {/* Muted is shown whatever goes on, with speaking, thinking and connecting beside it (on a phone, by the button alone then). */}
        {view.muted && <span className="muted">{given ? "ミュート中（通話には出力）" : "ミュート中"}</span>}
        {!(view.muted && (view.state === "idle" || view.state === "hearing")) && <span id="state-text">{STATES[view.state]}</span>}
      </span>
      <span id="timing" className="timing incall extra">{view.timing}</span>
      <span className="spacer" />
      <select id="mic-call" className="mic incall extra" aria-label="マイク" title={c.mic ? using : own} value={c.mic} onChange={(event) => c.choose({ mic: event.target.value })}>
        <option value="">{own}</option>
        {mics.map((mic) => <option key={mic.id} value={mic.id}>{mic.label}</option>)}
      </select>
      {setup?.inRoom && (
        <select
          id="extra-call" className="mic incall extra" aria-label="追加の入力" title="マイクのほかに入力する音（ほかのアプリの通話の相手など）"
          value={view.extra} disabled={!view.extra && view.state === "connecting"} onChange={(event) => c.setExtra(event.target.value)}
        >
          <option value="">追加の入力なし</option>
          {canShare() && <option value={SHARED}>追加：画面共有の音</option>}
          {others.map((mic) => <option key={mic.id} value={mic.id}>追加：{mic.label}</option>)}
        </select>
      )}
      {view.extra && (
        <button
          id="mute-extra" className="mute incall extra" type="button" aria-label="追加の入力をミュート" aria-pressed={view.extraMuted}
          title="追加の入力の音を、ほかの人にも AI にも送らない" onClick={() => c.muteExtra(!view.extraMuted)}
        >
          <MicIcon off={view.extraMuted} />
          追加の入力をミュート
        </button>
      )}
      {setup?.inRoom && ways.length > 0 && (
        <select
          id="output-call" className="mic incall extra" aria-label="通話への出力" title="読み上げと自分のマイクの音を、ほかのアプリの通話に送るためのデバイス"
          value={given ? view.output : ""} onChange={(event) => c.setOutput(event.target.value)}
        >
          <option value="">通話への出力なし</option>
          {ways.map((one) => <option key={one.id} value={one.id}>通話へ：{one.label}</option>)}
        </select>
      )}
      <label className="toggle incall extra" id="gate-call-row" hidden={!setup?.gate} title={setup?.gate ? `「${setup.gate}」と呼ばれたときだけ答える` : ""}>
        <input type="checkbox" id="gate-call" checked={settings.gate} onChange={(event) => c.choose({ gate: event.target.checked })} />
        <span className="switch" />
        会議モード
      </label>
      <button
        id="mute" className="mute incall" type="button" aria-label="ミュート" aria-pressed={view.muted} aria-keyshortcuts="M"
        title={`マイクの音を、ほかの人にも AI にも送らない（M キー）${given ? "。通話への出力は続ける" : ""}`} onClick={() => c.mute(!view.muted)}
      >
        <MicIcon off={view.muted} />
        <span className="wide">ミュート</span>
      </button>
      <button id="end" className="end incall" type="button" onClick={() => c.end()}><span className="wide">会話を</span>終える</button>
      <span id="account" className="account extra" hidden={!setup?.signed}>
        <b id="account-name">{setup?.signed}</b>
        <button id="logout" className="link" type="button" onClick={() => void c.logout()}>ログアウト</button>
      </span>
    </header>
  );
}
