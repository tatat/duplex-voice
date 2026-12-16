// The room by itself (room.html): the scene on the page, and a button for each of the calls a conversation makes
// to it (scene.ts), so that how it is drawn can be looked at with no server, no microphone and no model. Where the
// creature is, is the server's to say (character.py, Body): here it is said by hand, as the server would.
// Served by `npm run dev` only: the build takes index.html and what that asks for, which this is not.

import { StrictMode, useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import plan from "../../../duplex_voice/room.json";
import { RoomScene } from "./scene";
import "../style.css";

const PLACES: Record<string, { name: string; i: number; j: number; acts: Record<string, string> }> = plan.places;
const EXPRESSIONS: Record<string, string> = plan.expressions;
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

// Where the creature is, as the server would say it.
function State() {
  const [from, setFrom] = useState("sofa");
  const [to, setTo] = useState("kitchen");
  const [act, setAct] = useState("tea");
  const [elapsed, setElapsed] = useState(0);
  const [expression, setExpression] = useState("");
  const send = () => {
    const at = PLACES[from]!;
    // (The mode is the server's own account of why it is there: nothing is drawn by it.)
    void scene.state({
      type: "character.state", mode: "life", from: { i: at.i, j: at.j }, to: to || null, elapsed, act,
      ...(expression ? { expression, expression_left: 4 } : {}),
    });
  };
  return (
    <fieldset>
      <legend><code>state</code>：サーバーが保持する位置</legend>
      <Pick label="from" value={from} set={setFrom} options={places} />
      <Pick label="to" value={to} set={setTo} options={places} none="なし（from にいる）" />
      <Pick label="act" value={act} set={setAct} options={[...ACTS, ...POSES].map((key) => [key, key])} />
      <label>elapsed（秒）<input type="number" min={0} step={0.5} value={elapsed} onChange={(event) => setElapsed(Number(event.target.value) || 0)} /></label>
      <Pick label="expression" value={expression} set={setExpression} options={expressions} none="なし" />
      <button onClick={send}>state</button>
    </fieldset>
  );
}

function Bench() {
  const run = (on: boolean) => {
    drop();
    if (on) scene.start();
    else scene.stop();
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
        <State />
        <Said />
        <Heard />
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
