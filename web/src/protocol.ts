// What the server and the page say to each other, as the server sends and expects it. Nothing here is checked as it
// arrives: these are the shapes the Python side writes (server.py, room/session.py, live.py, character.py).

/** What `api/speakers` answers (or the Runtime's `op: speakers`), before a conversation. */
export interface Speakers {
  speakers: { id: string | number; name: string }[];
  default: string | number;
  /** Which engine it is (engines.py): what the page keeps of one's choices is kept under it. */
  engine: string;
  /** Its name, for people. */
  label: string;
  /** The model that says its answers, for the line under each. */
  says: string;
  /** It makes short sounds of listening, which one can do without. */
  nods: boolean;
  /** The page can exchange its voice with it directly. */
  webrtc: boolean;
  /** Its voice comes as it is to be heard, silence and all. */
  continuous: boolean;
  persona: string;
  /** Whether the conversation can be a meeting: the name the model is then called by, and how it begins. */
  gate: { name: string; on: boolean } | null;
  /** Who is in the page's room already. */
  room: Present;
  /** Who signed in, where the page went straight to the Runtime (direct.ts adds it). */
  signed?: string;
  /** Whether files can be attached to the conversation. */
  files: boolean;
}

/** A file attached to the conversation (files.py). `by`: whose page sent it ("": the expert made it). `url`: where
 *  it is read. */
export interface Attachment {
  id: string;
  name: string;
  mime: string;
  size: number;
  by: string;
  url: string;
}

/** A turn of the talk so far, as a page coming in is shown it; or what was written in the chat or attached meanwhile. */
export type Past = { role: "user" | "assistant"; text: string; name?: string; id?: number } | { note: string } | { file: Attachment };

/** Who is in a conversation, as its pages are told: also, in the order of `members`, who each one is, and the number
 *  their voice comes marked with for now (0: it is not passed on). */
export interface Roster extends Present {
  ids: string[];
  voices: number[];
}

export interface Present {
  members: string[];
  floor: string | null;
  /** Whose microphones are muted. */
  muted?: string[];
  /** Whether the conversation going on in the room is a meeting; absent where none is, or it cannot be one. */
  gate?: boolean;
}

// --- A conversation in a room (room/session.py, whichever engine talks in it), over /ws; and GPT-Live over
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

/** Something that has happened in the conversation's page (the one in the frame), with when: in seconds since the
 * conversation began. An operation of the page's definition, as the server did it (character.py, Body.event); or
 * something of the conversation itself, the last three of which this page says for itself (stage.ts). */
export type StageEvent =
  | { at: number; kind: "op"; name: string; args: Record<string, unknown>; why: "begin" | "whim" | "said" | "asked" }
  | { at: number; kind: "app"; name: "asking"; on: boolean }
  | { at: number; kind: "app"; name: "said"; seconds: number }
  | { at: number; kind: "app"; name: "hush" | "heard" };

export type LiveEvent =
  /** `sdp`: GPT-Live's answer to the offer this page sent (WebRTC). */
  | { type: "session.started"; name?: string; id: string; room?: string; gate?: boolean | null; sdp?: string }
  /** The room is a meeting from here on, or no longer one: whoever switched it. */
  | { type: "room.gate"; on: boolean }
  | { type: "clear" }
  // The voice in units: where one begins (0: what follows is of no unit) and where it has all been given. The page
  // says when it begins to play a unit, and when it is done with it (played to the end, or dropped by the page itself
  // for being too far behind): { type: "played", id, done }.
  | { type: "voice.unit"; id: number; end?: boolean }
  | { type: "pause" }
  | { type: "resume" }
  | ({ type: "room.members"; many?: boolean } & Roster)
  | { type: "room.history"; turns: Past[]; earlier: boolean }
  /** A file has come into the conversation: someone's, or the expert's. */
  | { type: "attachment"; file: Attachment }
  /** The expert wrote in the chat (Markdown). */
  | { type: "chat.note"; text: string }
  /** This page offered a file ({ type: "file.offer", ref, name, mime, size }): where to send it, as a form with
   *  `fields` and the file last, as `file`. Once sent, the page says so: { type: "file.sent", ref, id }. */
  | { type: "file.upload"; ref: number; id: string; url: string; fields: Record<string, string> }
  /** This page asked where a file is read as of now ({ type: "file.link", ref, id }): an address it was given
   *  earlier may have run out. `url` null: no such file. */
  | { type: "file.link"; ref: number; id: string; url: string | null }
  /** The file this page offered, or said it sent, is not taken. */
  | { type: "file.refused"; ref?: number; message: string }
  | { type: "room.summary"; text: string }
  | { type: "session.input_transcript.other"; turn: number; text: string; same: boolean; name?: string }
  | ({ type: "activity" } & ActivityEvent)
  /** The page in the frame, and all that has happened in it so far: as a page comes in, and when the page changes. */
  | { type: "stage.events"; page: { url: string; name: string }; now: number; events: StageEvent[] }
  /** One more thing has happened there. */
  | { type: "stage.event"; now: number; event: StageEvent }
  | ({ type: "session.input_transcript.delta" } & Transcript)
  | ({ type: "session.output_transcript.delta" } & Transcript)
  | { type: "opus" }
  | { type: "session.closed"; usage?: { seconds?: number }; reason?: string }
  | { type: "error"; error?: { message?: string } };

/** What the page sends to bring the sound of a call into the room it is in, on a connection of its own: the sound is
 *  then somebody in the room, and is told only that it is in (session.started) and that it is over. */
export interface CallStart {
  type: "start";
  room: string;
  call: true;
  opus?: boolean;
}

/** What the page sends as a conversation with such a model begins. */
export interface LiveStart {
  type: "start";
  persona: string;
  voice: string;
  gate?: boolean;
  room?: string;
  name?: string;
  /** The others' voices are sent too, and every frame of sound then says first whose it is (0: the model's), and
   *  one of somebody's, next, how it is sent (0: 16-bit samples, 1: an Opus packet). "opus": packets are taken, from
   *  those whose pages make them. The page always asks for them, and plays those it has not been told to leave out. */
  voices?: boolean | "opus";
  /** In a room: this page sends its microphone as Opus packets, one for each frame, and not as samples (until it
   *  says it cannot any more: `session.packs`, `on: false`). */
  opus?: boolean;
  /** The first pipeline: whether it makes short sounds of listening while one speaks. */
  backchannel?: boolean;
  /** GPT-Live over WebRTC: this page's offer. Its voice then goes between it and the model, and none comes this way. */
  sdp?: string;
}
