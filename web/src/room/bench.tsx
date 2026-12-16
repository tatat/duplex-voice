// The room by itself (room.html): the scene on the page, and a button for each of the calls a conversation makes
// to it (scene.ts), so that how it moves can be looked at with no server, no microphone and no model.
// Served by `npm run dev` only: the build takes index.html and what that asks for, which this is not.

import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import plan from "../../../duplex_voice/room.json";
import type { CharacterState } from "../protocol";
import { RoomScene } from "./scene";
import "../style.css";

const PLACES: Record<string, { name: string; i: number; j: number; acts: Record<string, string> }> = plan.places;
const EXPRESSIONS: Record<string, string> = plan.expressions;
const MODES: CharacterState["mode"][] = ["life", "talk", "think", "away"];
// What the scene draws apart from what is done at a place: on the way, arrived, turned to us.
const POSES = ["stand", "face", "listen", "walk"];
const ACTS = [...new Set(Object.values(PLACES).flatMap((place) => Object.keys(place.acts)))];

const scene = new RoomScene();
let turns = 0;
// The phrases of a reply still to come: dropped when it is cut off, when another begins, and at a start or a stop.
let coming: number[] = [];
const drop = () => {
  coming.forEach(clearTimeout);
  coming = [];
};

function Room() {
  const room = useRef<HTMLDivElement>(null);
  useEffect(() => {
    scene.mount(room.current!);
    scene.start();
    return () => {
      drop();
      scene.stop();
      scene.unmount();
    };
  }, []);
  return <div id="room" className="room" ref={room} />;
}

function Pick({ label, value, set, options, none }: { label: string; value: string; set: (value: string) => void; options: [string, string][]; none?: string }) {
  return (
    <label>
      {label}
      <select value={value} onChange={(event) => set(event.target.value)}>
        {none != null && <option value="">{none}</option>}
        {options.map(([key, name]) => <option key={key} value={key}>{key}（{name}）</option>)}
      </select>
    </label>
  );
}

const places: [string, string][] = Object.entries(PLACES).map(([key, place]) => [key, place.name]);
const expressions: [string, string][] = Object.entries(EXPRESSIONS);
const acts = (place: string): [string, string][] => Object.entries(PLACES[place]?.acts ?? {});

// The voice's words: all at once, or a phrase at a time as the server sends them (the whole so far, each time).
function Said() {
  const [text, setText] = useState("お茶を淹れてくるのだ。ちょっと待っててほしいのだ。戻ったら続きを話すのだ。");
  const [opus, setOpus] = useState(false);
  const [phrased, setPhrased] = useState(true);
  const say = () => {
    const turn = ++turns;
    drop();
    if (!phrased) return scene.said(turn, text, opus);
    const phrases = text.match(/[^、。！？!?]+[、。！？!?]*/g) ?? [text];
    coming = phrases.map((_, k) => window.setTimeout(() => scene.said(turn, phrases.slice(0, k + 1).join(""), opus), k * 900));
  };
  return (
    <fieldset>
      <legend><code>said</code> / <code>hush</code>：モデルの発話</legend>
      <input type="text" value={text} onChange={(event) => setText(event.target.value)} />
      <label><input type="checkbox" checked={phrased} onChange={(event) => setPhrased(event.target.checked)} />文節ごとに送る</label>
      <label><input type="checkbox" checked={opus} onChange={(event) => setOpus(event.target.checked)} />opus</label>
      <button onClick={say}>said</button>
      <button onClick={() => { drop(); scene.hush(); }}>hush</button>
    </fieldset>
  );
}

function Heard() {
  const [text, setText] = useState("ずんだもん、今日の天気を教えて");
  const [name, setName] = useState("");
  return (
    <fieldset>
      <legend><code>heard</code>：利用者の発話</legend>
      <input type="text" value={text} onChange={(event) => setText(event.target.value)} />
      <label>名前<input value={name} onChange={(event) => setName(event.target.value)} size={8} /></label>
      <button onClick={() => scene.heard(++turns, text, name || undefined)}>heard</button>
    </fieldset>
  );
}

// What a model asks of it by name, where the page decides the rest (GPT-Live, the first pipeline).
function Move() {
  const [go, setGo] = useState("kitchen");
  const [act, setAct] = useState("");
  const [expression, setExpression] = useState("");
  return (
    <fieldset>
      <legend><code>event</code>：場所、動作、表情の指示</legend>
      <Pick label="go" value={go} set={(value) => { setGo(value); setAct(""); }} options={places} none="なし" />
      <Pick label="do" value={act} set={setAct} options={go ? acts(go) : ACTS.map((key) => [key, key])} none="なし" />
      <Pick label="expression" value={expression} set={setExpression} options={expressions} none="なし" />
      <button onClick={() => void scene.event({ go: go || undefined, do: act || undefined, expression: expression || undefined })}>event</button>
    </fieldset>
  );
}

// Where the creature is, as a Nova Sonic room's server would say it: the page only draws that.
function State({ following, follow, sent }: { following: boolean; follow: (on: boolean) => void; sent: (mode: CharacterState["mode"]) => void }) {
  const [mode, setMode] = useState<CharacterState["mode"]>("away");
  const [from, setFrom] = useState("sofa");
  const [to, setTo] = useState("kitchen");
  const [act, setAct] = useState("tea");
  const [elapsed, setElapsed] = useState(0);
  const [expression, setExpression] = useState("");
  const send = () => {
    const at = PLACES[from]!;
    void scene.state({
      type: "character.state", mode, from: { i: at.i, j: at.j }, to: to || null, elapsed, act,
      ...(expression ? { expression, expression_left: 4 } : {}),
    });
    sent(mode);
  };
  return (
    <fieldset>
      <legend><code>follow</code> / <code>state</code>：サーバーが保持する位置（Nova Sonic の部屋）</legend>
      <label><input type="checkbox" checked={following} onChange={(event) => follow(event.target.checked)} />follow</label>
      <Pick label="mode" value={mode} set={(value) => setMode(value as CharacterState["mode"])} options={MODES.map((key) => [key, key])} />
      <Pick label="from" value={from} set={setFrom} options={places} />
      <Pick label="to" value={to} set={setTo} options={places} none="なし（from にいる）" />
      <Pick label="act" value={act} set={setAct} options={[...ACTS, ...POSES].map((key) => [key, key])} />
      <label>elapsed（秒）<input type="number" min={0} step={0.5} value={elapsed} onChange={(event) => setElapsed(Number(event.target.value) || 0)} /></label>
      <Pick label="expression" value={expression} set={setExpression} options={expressions} none="なし" />
      <button onClick={send}>state</button>
    </fieldset>
  );
}

// The switches show what the scene holds: it passes over `thinking` while it is stopped or following, takes the
// mode of a `state` as whether a question is with opus, and ends the following at a start or a stop (scene.ts).
function Bench() {
  const [running, setRunning] = useState(true); // begun as the room is put on the page (Room)
  const [following, setFollowing] = useState(false);
  const [thinking, setThinking] = useState(false);
  const run = (on: boolean) => {
    drop();
    if (on) scene.start();
    else scene.stop();
    setRunning(on);
    setFollowing(false);
    if (on) setThinking(false);
  };
  const follow = (on: boolean) => {
    scene.follow(on);
    setFollowing(on);
  };
  const think = (on: boolean) => {
    void scene.thinking(on);
    setThinking(on);
  };
  return (
    <div className="apart">
      <div className="stage"><Room /></div>
      <div className="side bench">
        <fieldset>
          <legend><code>start</code> / <code>stop</code>：会話の開始と終了</legend>
          <button onClick={() => run(true)}>start</button>
          <button onClick={() => run(false)}>stop</button>
        </fieldset>
        <Said />
        <Heard />
        <fieldset>
          <legend><code>thinking</code>：Opus への問い合わせ中</legend>
          <label><input type="checkbox" checked={thinking} disabled={!running || following} onChange={(event) => think(event.target.checked)} />thinking</label>
        </fieldset>
        <Move />
        <State following={following} follow={follow} sent={(mode) => running && setThinking(mode === "think")} />
      </div>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <Bench />
  </StrictMode>,
);

// Changed while the page is open, any of this is loaded afresh: put in place piece by piece, a second scene
// and a second root would run beside the first.
import.meta.hot?.on("vite:beforeUpdate", () => location.reload());
