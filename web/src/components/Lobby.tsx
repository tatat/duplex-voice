// Before a conversation: the room as it is now, and how this page will talk in it.

import type { Conversation, View } from "../conversation";
import { CopyLink } from "./CopyLink";
import { Log } from "./Log";
import { People } from "./People";

export function Lobby({ c, view }: { c: Conversation; view: View }) {
  const { setup, settings, mics } = view;
  const probe = () => void c.probeMics();
  return (
    <div id="lobby" className="center screen">
      <div className="card">
        <div id="room-part" className="part" hidden={!setup?.inRoom}>
          <div className="section-title">部屋</div>
          <div className="room-head"><code className="room-id">{c.room}</code><CopyLink room={c.room} /></div>
          <People id="lobby-people" members={view.members} floor={view.floor} me={view.me} mutes={view.mutes} />
          <div className="empty-note">リンクを送った人は、同じ会話に入れます。</div>
        </div>

        <div className="part">
          <div className="section-title">この会話の設定</div>
          <label className="field" id="name-row" hidden={Boolean(setup?.signed) || !setup?.inRoom}>名前
            <input id="name" maxLength={20} placeholder="ほかの人に見える名前" value={settings.name} onChange={(event) => c.choose({ name: event.target.value })} />
          </label>
          <label className="field">声
            <select id="speaker" value={settings.speaker} onChange={(event) => c.choose({ speaker: event.target.value })}>
              {setup?.speakers.map((speaker) => <option key={speaker.id} value={speaker.id}>{speaker.name}</option>)}
            </select>
          </label>
          <label className="field">マイク
            <select id="mic" value={c.mic} onChange={(event) => c.choose({ mic: event.target.value })} onPointerDown={probe} onFocus={probe}>
              <option value="">既定のマイク</option>
              {mics.map((mic) => <option key={mic.id} value={mic.id}>{mic.label}</option>)}
            </select>
          </label>
          <label className="field" id="transport-row" hidden={setup?.engine !== "gpt-live"}>接続
            <select id="transport" value={settings.transport} onChange={(event) => c.choose({ transport: event.target.value === "webrtc" ? "webrtc" : "ws" })}>
              <option value="ws">WebSocket（音が欠けない）</option>
              <option value="webrtc">WebRTC（遅れが小さい）</option>
            </select>
          </label>
          {/* With a model that listens and speaks by itself, the model decides that. */}
          <label className="check" id="backchannel-row" hidden={!setup?.nods}>
            <input type="checkbox" id="backchannel" checked={settings.backchannel} onChange={(event) => c.choose({ backchannel: event.target.checked })} />
            <span>相づち<small>話の途中で相づちを打つ</small></span>
          </label>
          <label className="check" id="gate-row" hidden={!setup?.gate}>
            <input type="checkbox" id="gate" checked={settings.gate} disabled={view.held} onChange={(event) => c.choose({ gate: event.target.checked })} />
            <span>会議モード<small><span className="gate-name">{setup?.gate ? `「${setup.gate}」` : ""}</span>と呼ばれたときだけ答える</small>
              <small id="gate-held" hidden={!view.held}>この部屋は会話中で、いまは{settings.gate ? "会議モード" : "1 対 1"}です。入ってから切り替えられます。</small></span>
          </label>
          <label className="check" id="voices-row" hidden={!setup?.inRoom}>
            <input type="checkbox" id="voices" checked={settings.voices} onChange={(event) => c.choose({ voices: event.target.checked })} />
            <span>ほかの人の声を聞く<small>離れた場所から入る人の声が、ここで聞こえる。同じ場所に集まっているなら切る</small></span>
          </label>
          <details className="more"><summary>人物設定</summary>
            <textarea id="persona" rows={4} placeholder="空にすると、既定の人物になります。" value={settings.persona} onChange={(event) => c.choose({ persona: event.target.value })} />
          </details>
        </div>

        <button id="enter" className="primary" type="button" disabled={!setup} onClick={() => c.enter()}>
          {view.failed ? "会話を始められません" : !setup ? "準備しています…" : setup.inRoom ? "会話に入る" : "会話を始める"}
        </button>
        <p id="notice" className="notice" role="alert">{view.notice}</p>
      </div>

      <section id="past" className="past" hidden={!view.past}>
        <div className="section-title">さっきの会話</div>
        {view.past && <Log turns={view.turns} doings={view.doings} />}
      </section>
    </div>
  );
}
