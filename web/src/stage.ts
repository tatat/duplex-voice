// What the voice lives in: a page of its own, in a frame (duplex_voice/pages: the room the app comes with, or one
// written for the conversation), with what is said in bubbles over it.
//
// What is drawn in the frame is the page's own business. It is sent what happens (stage.js is its end of this), and
// nothing comes back from it: the operations done to the creature and its place, as the server sends them (the same
// to everyone, each with when), and what this page alone knows the moment of, the voice being heard here.
//
// The conversation reaches it through a few calls (the engines make them):
//   start() / stop()            the conversation begins / ends
//   shown(told) / done(told)    the page there is with all that has happened / one more thing that has
//   said(turn, text, opus)      what the voice has said so far in a turn (the whole of it, each time)
//   heard(turn, text, name)     what a person has said so far in a turn
//   hush()                      the voice was cut off
//
// The frame is kept from this page, its storage and its cookies (sandbox). A page given out beside this one may run
// scripts and nothing else: it is then of no origin at all. One written in a conversation is given out at an origin
// of its own, and is left that origin, so that it may load its own files as any page does. The bubbles are this
// page's, and what is said stays out of the frame: the page in it is told that the voice speaks, and for how long,
// not what it says.

import type { StageEvent } from "./protocol";

/** What a bubble holds, whether or not it is on the page yet. */
interface Bubble {
  turn: number | null;
  text: string;
  name: string;
  shown: boolean;
  hide: number;
}

interface Parts {
  el: HTMLElement;
  say: HTMLElement;
  hear: HTMLElement;
}

// As much of what it says as has been said by `until` (when the mouth stops), and a little more: a long reply that
// comes all at once fills the bubble as it is said, and the bubble keeps its last lines, not its first.
const CHAR_MS = 130, AHEAD = 6;
function spoken(text: string, until: number, now = performance.now()): string {
  const left = Math.max(0, Math.ceil((until - now) / CHAR_MS) - AHEAD);
  return text.slice(0, Math.max(0, text.length - left));
}

export class Stage {
  private parts: Parts | null = null;
  private frame: HTMLIFrameElement | null = null;
  private loaded = false; // the page in the frame is there to be told
  private url = "";
  private events: StageEvent[] = [];
  private ahead = 0; // the conversation's clock (seconds since it began, as the server counts) less this page's
  private ticking = 0;
  private running = false;
  private talkUntil = 0;
  private say: Bubble & { opus: boolean } = { turn: null, text: "", name: "", shown: false, hide: 0, opus: false };
  private hear: Bubble = { turn: null, text: "", name: "", shown: false, hide: 0 };

  /** Into `el`, which is on the page from now until `unmount`. */
  mount(el: HTMLElement): void {
    const bubble = (cls: string) => {
      const made = document.createElement("div");
      made.className = `room-bubble ${cls}`;
      made.setAttribute("aria-hidden", "true"); // the log beside it says it all again, for a screen reader
      made.innerHTML = `<b></b><span></span>`;
      return made;
    };
    const say = bubble("say"), hear = bubble("hear");
    el.replaceChildren(say, hear);
    this.parts = { el, say, hear };
    if (this.url) this.load();
    this.bubbles();
  }

  unmount(): void {
    this.parts?.el.replaceChildren();
    this.parts = null;
    this.frame = null;
    this.loaded = false;
  }

  private now(): number {
    return performance.now() / 1000 + this.ahead;
  }

  // The page there is, into a frame of its own: told all that has happened once it is there.
  private load(): void {
    const P = this.parts;
    if (!P) return;
    this.frame?.remove();
    this.loaded = false;
    const frame = (this.frame = document.createElement("iframe"));
    // (Left this page's origin, a page could reach all that this one can: only another's is left to it.)
    frame.setAttribute("sandbox", new URL(this.url).origin === location.origin ? "allow-scripts" : "allow-scripts allow-same-origin");
    frame.referrerPolicy = "no-referrer";
    frame.title = "声の主が過ごしている場所";
    frame.addEventListener("load", () => {
      if (this.frame !== frame) return;
      this.loaded = true;
      this.tell({ type: "init", now: this.now(), events: this.events });
    });
    frame.src = this.url;
    P.el.prepend(frame);
  }

  private tell(message: unknown): void {
    // (To whatever is in the frame, which has no origin to name: the frame can hold nothing but the page it was given.)
    if (this.loaded) this.frame?.contentWindow?.postMessage(message, "*");
  }

  // Something has happened: kept for a page that loads later, and told to the one there is.
  private add(event: StageEvent): void {
    this.events.push(event);
    this.tell({ type: "event", now: this.now(), event });
  }

  // The bubbles as they are held, onto the page (if it is there).
  private bubbles(): void {
    const P = this.parts;
    if (!P) return;
    for (const [el, held] of [[P.say, this.say], [P.hear, this.hear]] as const) {
      el.querySelector("b")!.textContent = held.name;
      if (held !== this.say) el.querySelector("span")!.textContent = held.text; // what is said fills as it is said (tick)
      el.classList.toggle("shown", held.shown);
    }
    P.say.classList.toggle("opus", this.say.opus);
  }

  private tick = (): void => {
    const now = performance.now();
    if (this.say.hide && now > this.say.hide) { this.say.shown = false; this.say.hide = 0; this.bubbles(); }
    if (this.hear.hide && now > this.hear.hide) { this.hear.shown = false; this.hear.hide = 0; this.bubbles(); }
    const span = this.parts?.say.lastElementChild;
    if (span && this.say.text) {
      const sofar = spoken(this.say.text, this.talkUntil, now);
      if (span.textContent !== sofar) span.textContent = sofar;
    }
  };

  start(): void {
    this.stop();
    // Nothing is left of the conversation before: its page goes too, until the server says which there is now.
    this.events = [];
    this.url = "";
    this.ahead = 0;
    this.frame?.remove();
    this.frame = null;
    this.loaded = false;
    this.talkUntil = 0;
    this.say = { turn: null, text: "", name: "", shown: false, hide: 0, opus: false };
    this.hear = { turn: null, text: "", name: "", shown: false, hide: 0 };
    this.bubbles();
    this.running = true;
    this.ticking = window.setInterval(this.tick, 60);
  }

  stop(): void {
    this.running = false;
    clearInterval(this.ticking);
  }

  /** The page there is, and all that has happened in it so far (`now`: the present, on the clock the events are
   * timed by). Every page in the room is told the same. */
  shown(told: { page: { url: string }; now: number; events: StageEvent[] }): void {
    if (!this.running) return;
    this.ahead = told.now - performance.now() / 1000;
    this.events = [...told.events];
    const url = new URL(told.page.url, document.baseURI).href;
    if (url !== this.url || !this.frame) {
      this.url = url;
      this.load();
    } else this.tell({ type: "init", now: this.now(), events: this.events });
  }

  /** One more thing has happened (`now`: the present then, which this page's clock is not left behind). */
  done(told: { now: number; event: StageEvent }): void {
    if (!this.running) return;
    this.ahead = Math.max(this.ahead, told.now - performance.now() / 1000);
    this.add(told.event);
  }

  said(turn: number, text: string, opus = false): void {
    if (!this.running || !text.trim()) return;
    const same = this.say.turn === turn, added = same ? text.length - this.say.text.length : text.length;
    // The words come a phrase at a time, as the phrase begins: the mouth moves for about as long as it takes to say.
    // A new reply begins now, whatever the last one was guessed to take.
    const now = performance.now(), seconds = Math.max(0, added) * CHAR_MS / 1000;
    if (!same) this.add({ at: this.now(), kind: "app", name: "hush" });
    this.talkUntil = (same ? Math.max(this.talkUntil, now) : now) + seconds * 1000;
    if (seconds) this.add({ at: this.now(), kind: "app", name: "said", seconds });
    this.say = { turn, text, name: "", shown: true, hide: this.talkUntil + 3500, opus };
    this.bubbles();
    const span = this.parts?.say.lastElementChild;
    if (span) span.textContent = spoken(text, this.talkUntil, now); // the rest as it is said (tick)
  }

  heard(turn: number, text: string, name?: string): void {
    if (!this.running || !text.trim()) return;
    if (this.hear.turn !== turn) this.add({ at: this.now(), kind: "app", name: "heard" });
    this.hear = { turn, text, name: name ?? "", shown: true, hide: performance.now() + 3500 };
    this.bubbles();
  }

  hush(): void {
    this.talkUntil = 0;
    this.add({ at: this.now(), kind: "app", name: "hush" });
    this.say.shown = false;
    this.say.hide = 0;
    this.bubbles();
  }
}
