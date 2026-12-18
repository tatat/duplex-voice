// What the server and the page say to each other, as the server sends and expects it. Nothing here is checked as it
// arrives: these are the shapes the Python side writes (server.py, nova/session.py, live.py, character.py).

/** What `api/speakers` answers (or the Runtime's `op: speakers`), before a conversation. */
export interface Speakers {
  speakers: { id: string | number; name: string }[];
  default: string | number;
  /** "voicevox", "polly", "gpt-live", "nova-sonic" or "nova-sonic-voicevox". */
  engine: string;
  persona: string;
  /** Whether the conversation can be a meeting: the name the model is then called by, and how it begins. */
  gate?: { name: string; on: boolean } | null;
  /** Who is in the page's room already. */
  room?: Present;
  /** Who signed in, where the page went straight to the Runtime (direct.ts adds it). */
  signed?: string;
}

export interface Present {
  members: string[];
  floor: string | null;
  /** Whose microphones are muted. */
  muted?: string[];
  /** Whether the conversation going on in the room is a meeting; absent where none is, or it cannot be one. */
  gate?: boolean;
}

// --- A conversation in a room (nova/session.py, whichever engine talks in it), over /ws/sonic; and GPT-Live over
// WebRTC's data channel.

export interface Transcript {
  delta?: string;
  start_ms?: number;
  end_ms?: number;
  wait_ms?: number; // Nova Sonic's server: how long after the user's last word this began, as it measured it
  /** Nova Sonic: the turn's number in the room's transcript. */
  turn?: number;
  /** Who said it, with several in the room. */
  name?: string;
}

export interface ActivityEvent {
  text: string;
  /** Something that takes a while, until `done`. */
  key?: string;
  done?: boolean;
}

/** Where the creature is, as the server has it (character.py, Body.state): told by every engine's server. */
export interface CharacterState {
  type: "character.state";
  /** Why it is there, as the server keeps it: not drawn. */
  mode: "life" | "talk" | "think" | "away";
  from: { i: number; j: number };
  to?: string | null;
  elapsed?: number;
  act: string;
  expression?: string;
  expression_left?: number;
}

export type LiveEvent =
  | { type: "session.started"; name?: string; room?: string; gate?: boolean | null }
  /** The room is a meeting from here on, or no longer one: whoever switched it. */
  | { type: "room.gate"; on: boolean }
  | { type: "clear" }
  // The voice in units: where one begins (0: what follows is of no unit) and where it has all been given. The page
  // says when it begins to play a unit, and when it is done with it (played to the end, or dropped by the page itself
  // for being too far behind): { type: "played", id, done }.
  | { type: "voice.unit"; id: number; end?: boolean }
  | { type: "pause" }
  | { type: "resume" }
  | ({ type: "room.members"; many?: boolean } & Present)
  | { type: "room.history"; turns: { role: "user" | "assistant"; text: string; name?: string; id?: number }[]; earlier: boolean }
  | { type: "room.summary"; text: string }
  | { type: "session.input_transcript.other"; turn: number; text: string; same: boolean; name?: string }
  | ({ type: "activity" } & ActivityEvent)
  | CharacterState
  | ({ type: "session.input_transcript.delta" } & Transcript)
  | ({ type: "session.output_transcript.delta" } & Transcript)
  | { type: "opus" }
  | { type: "talk.started"; id: string } // GPT-Live: what the server calls its record of the conversation (live.py, TALKS)
  | { type: "session.delegation.created"; delegation: { id: string; target: string } }
  | { type: "session.closed"; usage?: { seconds?: number }; reason?: string }
  | { type: "error"; error?: { message?: string } }
  | { type: "session.usage.updated" };

/** What the page sends as a conversation with such a model begins. */
export interface LiveStart {
  type: "start";
  persona: string;
  voice: string;
  gate?: boolean;
  room?: string;
  name?: string;
  /** In a room: the others' voices are sent too, and every frame of sound then says first whose it is (0: the
   *  model's), and one of somebody's, next, how it is sent (0: 16-bit samples, 1: an Opus packet). "opus": packets
   *  are taken, from those whose pages make them. */
  voices?: boolean | "opus";
  /** In a room: this page sends its microphone as Opus packets, one for each frame, and not as samples (until it
   *  says it cannot any more: `session.packs`, `on: false`). */
  opus?: boolean;
  /** The first pipeline: whether it makes short sounds of listening while one speaks. */
  backchannel?: boolean;
}
