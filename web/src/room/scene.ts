// The room the voice lives in: a small isometric room, and a round creature in it that keeps itself busy
// (tea in the kitchen, a book on the sofa) until it is talked to. Spoken to, it turns round; speaking, it
// comes to the front; while opus thinks behind it, it sits at the desk. All of that is the server's to decide
// (character.py, Body), the same whichever model does the talking: this draws where the server says it is, and
// puts what is said in bubbles.
//
// The conversation reaches it through a few calls (the engines make them):
//   start() / stop()            the conversation begins / ends
//   state(event)                where the creature is, as the server has it
//   said(turn, text, opus)      what the voice has said so far in a turn (the whole of it, each time)
//   heard(turn, text, name)     what a person has said so far in a turn
//   hush()                      the voice was cut off
//
// Places and activities have names, not coordinates: the server says "to the desk, set off so long ago", and the
// page works out the way there, by the rules the server keeps to as well.
//
// It moves at every frame, so it is drawn by hand into an element React only puts on the page (mount / unmount).

import plan from "../../../duplex_voice/room.json";
import type { CharacterState } from "../protocol";
import { CREATURE, ROOM_W, ROOM_H, iso, scenery, svg } from "./scenery";

interface Spot {
  i: number;
  j: number;
}

interface Place extends Spot {
  name: string;
  look: { sx: number; back: boolean };
  acts: Record<string, string>;
}

// Where it can be, which way it faces there (sx: left or right; back: its back to us), what it does there, and
// the faces it can make: room.json, which the server reads too, to move it and for the tool that lets a model do so.
// So are the middle of the room, which the way from one place to another goes through, and how fast it walks:
// with them, the server and every page work out the same walk from where it began and how long ago.
const PLACES: Record<string, Place> = plan.places;
const EXPRESSIONS = Object.keys(plan.expressions);
const HUB: Spot = plan.hub, NEAR: number = plan.near, SPEED: number = plan.speed;
const SITTING = new Set(["read", "doze", "write", "research"]);

interface Route {
  points: Spot[];
  began: number;
  place: string;
  done: (arrived: boolean) => void;
  plan: number;
}

interface Parts {
  el: HTMLElement;
  stage: SVGGElement;
  furniture: { depth: number; el: SVGGElement }[];
  body: SVGGElement;
  say: HTMLElement;
  hear: HTMLElement;
  screen: Element;
  hop: Element;
  shape: Element;
  shadow: Element;
  face: Element;
  eyes: Element[];
  mouth: Element;
  book: Element;
  cup: Element;
  zzz: Element;
  sprout: Element;
}

/** What a bubble holds, whether or not it is on the page yet. */
interface Bubble {
  turn: number | null;
  text: string;
  name: string;
  shown: boolean;
  hide: number;
}

// The way from where it stands to a place, by the middle of the room unless the place is close (as character.route).
function route(start: Spot, place: string): Spot[] {
  const target = PLACES[place]!;
  const near = Math.hypot(target.i - start.i, target.j - start.j) < NEAR;
  return [{ i: start.i, j: start.j }, ...(near ? [] : [HUB]), { i: target.i, j: target.j }];
}

// Where one is, `walked` tiles along the way, which way one is heading, and whether that is the end.
function along(points: Spot[], walked: number): Spot & { di: number; dj: number; done: boolean } {
  for (let k = 1; k < points.length; k++) {
    const a = points[k - 1]!, b = points[k]!, di = b.i - a.i, dj = b.j - a.j, length = Math.hypot(di, dj);
    if (walked < length) return { i: a.i + di * walked / length, j: a.j + dj * walked / length, di, dj, done: false };
    walked -= length;
  }
  return { ...points.at(-1)!, di: 0, dj: 0, done: true };
}

// As much of what it says as has been said by `until` (when the mouth stops), and a little more: a long reply that
// comes all at once fills the bubble as it is said, and the bubble keeps its last lines, not its first.
const CHAR_MS = 130, AHEAD = 6;
function spoken(text: string, until: number, now = performance.now()): string {
  const left = Math.max(0, Math.ceil((until - now) / CHAR_MS) - AHEAD);
  return text.slice(0, Math.max(0, text.length - left));
}

export class RoomScene {
  private parts: Parts | null = null;
  private frame = 0;
  private running = false;
  // The creature: where it stands (in tiles), which way it faces, what it is doing, and until when its mouth moves.
  private creature = {
    i: 0, j: 0, sx: 1, back: false, pose: "read", // put on the sofa by start
    route: null as Route | null, plan: 0, // plan: bumped whenever it is told to be elsewhere, so that the walk it was on gives way
    talkUntil: 0,
    expression: "neutral", expressionUntil: 0,
  };
  private say: Bubble & { opus: boolean } = { turn: null, text: "", name: "", shown: false, hide: 0, opus: false };
  private hear: Bubble = { turn: null, text: "", name: "", shown: false, hide: 0 };

  /** Draw the room into `el`, which is on the page from now until `unmount`. */
  mount(el: HTMLElement): void {
    const { base, things } = scenery();
    const root = svg("svg", { viewBox: `0 0 ${ROOM_W} ${ROOM_H}`, role: "img", "aria-label": "声の主が過ごしている部屋" });
    root.append(svg("g", {}, base));
    const stage = svg("g");
    const furniture = things.map(({ depth, html }) => {
      const thing = svg("g", {}, html);
      stage.append(thing);
      return { depth, el: thing };
    });
    const body = svg("g", {}, CREATURE);
    stage.append(body);
    root.append(stage);
    const bubble = (cls: string) => {
      const made = document.createElement("div");
      made.className = `room-bubble ${cls}`;
      made.setAttribute("aria-hidden", "true"); // the log beside it says it all again, for a screen reader
      made.innerHTML = `<b></b><span></span>`;
      return made;
    };
    const say = bubble("say"), hear = bubble("hear");
    el.replaceChildren(root, say, hear);
    const q = (selector: string) => body.querySelector(selector)!;
    this.parts = {
      el, stage, furniture, body, say, hear, screen: root.querySelector("#room-screen")!,
      hop: q(".hop"), shape: q(".body"), shadow: q(".shadow"), face: q(".face"), eyes: [...body.querySelectorAll(".eye")],
      mouth: q(".mouth"), book: q(".book"), cup: q(".cup"), zzz: q(".zzz"), sprout: q(".sprout"),
    };
    this.bubbles();
  }

  unmount(): void {
    this.parts?.el.replaceChildren();
    this.parts = null;
  }

  // The bubbles as they are held, onto the page (if the room is on it).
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

  // Off to a place, set off `elapsed` seconds ago. Resolves true on arrival, false if something else came up first.
  private go(place: string, elapsed = 0): Promise<boolean> {
    const c = this.creature;
    c.route?.done(false);
    return new Promise((done) => {
      c.route = { points: route(c, place), began: performance.now() - elapsed * 1000, place, done, plan: c.plan };
      c.pose = "walk";
    });
  }

  private settle(place: string, act: string): void {
    const c = this.creature, at = PLACES[place]!;
    c.sx = at.look.sx;
    c.back = at.look.back;
    c.pose = act;
  }

  private tick = (t: number): void => {
    this.frame = requestAnimationFrame(this.tick);
    const c = this.creature, P = this.parts;
    const now = performance.now();
    // Walking: where it is by the clock, from where and when it set off (not by the frame: displays differ).
    if (c.route) {
      if (c.route.plan !== c.plan) {
        c.route.done(false);
        c.route = null;
      } else {
        const at = along(c.route.points, (now - c.route.began) / 1000 * SPEED);
        c.i = at.i;
        c.j = at.j;
        if (at.done) {
          const { done } = c.route;
          c.route = null;
          c.pose = "stand";
          done(true);
        } else {
          if (Math.abs(at.di - at.dj) > 0.01) c.sx = at.di - at.dj > 0 ? 1 : -1;
          c.back = at.di + at.dj < -0.01;
        }
      }
    }
    if (c.expression !== "neutral" && now > c.expressionUntil) c.expression = "neutral";
    if (this.say.hide && now > this.say.hide) { this.say.shown = false; this.say.hide = 0; this.bubbles(); }
    if (this.hear.hide && now > this.hear.hide) { this.hear.shown = false; this.hear.hide = 0; this.bubbles(); }
    if (!P) return; // not on the page just now: it goes on all the same

    const [x, y] = iso(c.i, c.j);
    const talking = now < c.talkUntil;
    const front = c.pose === "face" || c.pose === "listen", back = !front && c.back;
    let bob = 0, squash = 1 + 0.025 * Math.sin(t / 500);
    if (c.pose === "walk") {
      const s = Math.abs(Math.sin(t / 130));
      bob = -s * 9;
      squash = 0.86 + 0.2 * s;
    } else if (SITTING.has(c.pose)) squash = 0.9 + 0.02 * Math.sin(t / (c.pose === "doze" ? 900 : 500));
    else if (talking) squash = 1 + 0.04 * Math.abs(Math.sin(t / 140));
    if (c.expression === "surprised") bob -= 4;
    P.body.setAttribute("transform", `translate(${x.toFixed(1)},${y.toFixed(1)})`);
    P.hop.setAttribute("transform", `translate(0,${bob.toFixed(1)})`);
    P.shape.setAttribute("transform", `scale(${((front ? 1 : c.sx) / Math.sqrt(squash)).toFixed(3)},${squash.toFixed(3)})`);
    P.shadow.setAttribute("rx", (15 + bob * 0.5).toFixed(1));
    P.face.setAttribute("visibility", back ? "hidden" : "visible");
    const off = front ? 0 : 3;
    const sleepy = c.pose === "doze" || c.expression === "sleepy", blink = t % 3400 < 130;
    const eyeRy = sleepy || blink ? 0.5 : c.expression === "happy" ? 1.1 : c.expression === "surprised" ? 3.4 : 2.8;
    P.eyes.forEach((eye, k) => {
      eye.setAttribute("cx", String((k ? 6 : -6) + off));
      eye.setAttribute("ry", String(eyeRy));
    });
    P.mouth.setAttribute("cx", String(off));
    P.mouth.setAttribute("rx", String(c.expression === "happy" ? 3.5 : 2));
    P.mouth.setAttribute("ry", (talking ? 1 + Math.abs(Math.sin(t / 90)) * 2.6 : c.expression === "surprised" ? 2.4 : c.expression === "happy" ? 1.6 : 0.8).toFixed(1));
    P.book.setAttribute("visibility", c.pose === "read" || c.pose === "browse" ? "visible" : "hidden");
    P.cup.setAttribute("visibility", c.pose === "tea" ? "visible" : "hidden");
    P.zzz.setAttribute("visibility", c.pose === "doze" ? "visible" : "hidden");
    P.sprout.setAttribute("d", `M0 -39 Q${(1 + Math.sin(t / 400) * 2).toFixed(1)} -46 0 -50`);
    P.screen.setAttribute("fill", (c.pose === "research" || c.pose === "write") && Math.floor(t / 300) % 2 ? "#85B7EB" : "#888780");
    // Drawn in front of what stands behind it, and behind what stands in front.
    const depth = c.i + c.j, next = P.furniture.find((f) => f.depth > depth)?.el ?? null;
    if (P.body.nextSibling !== next) P.stage.insertBefore(P.body, next);
    // The bubble rides above its head, kept inside the room.
    const scale = P.el.clientWidth / ROOM_W;
    const width = P.say.offsetWidth;
    const left = Math.max(6, Math.min(P.el.clientWidth - width - 6, x * scale - width * 0.3));
    P.say.style.left = `${left.toFixed(0)}px`;
    P.say.style.top = `${((y - 64 + bob) * scale).toFixed(0)}px`;
    if (this.say.text) {
      const sofar = spoken(this.say.text, c.talkUntil, now), span = P.say.lastElementChild!;
      if (span.textContent !== sofar) span.textContent = sofar;
    }
  };

  start(): void {
    this.stop();
    // On the sofa, until the server says where it is (which it does as the conversation begins).
    Object.assign(this.creature, { i: PLACES.sofa!.i, j: PLACES.sofa!.j, route: null, talkUntil: 0, expression: "neutral" });
    this.settle("sofa", "read");
    this.say = { turn: null, text: "", name: "", shown: false, hide: 0, opus: false };
    this.hear = { turn: null, text: "", name: "", shown: false, hide: 0 };
    this.bubbles();
    this.running = true;
    this.frame = requestAnimationFrame(this.tick);
  }

  stop(): void {
    this.running = false;
    this.creature.plan++;
    cancelAnimationFrame(this.frame);
    this.creature.route?.done(false); // nothing will walk it to its end now: whoever waits for the arrival is told
    this.creature.route = null;
  }

  said(turn: number, text: string, opus = false): void {
    if (!this.running || !text.trim()) return;
    const c = this.creature;
    const same = this.say.turn === turn, added = same ? text.length - this.say.text.length : text.length;
    // The words come a phrase at a time, as the phrase begins: the mouth moves for about as long as it takes to say.
    // A new reply begins now, whatever the last one was guessed to take.
    const now = performance.now();
    c.talkUntil = (same ? Math.max(c.talkUntil, now) : now) + Math.max(0, added) * CHAR_MS;
    this.say = { turn, text, name: "", shown: true, hide: c.talkUntil + 3500, opus };
    this.bubbles();
    const span = this.parts?.say.lastElementChild;
    if (span) span.textContent = spoken(text, c.talkUntil, now); // the rest as it is said (tick)
  }

  heard(turn: number, text: string, name?: string): void {
    if (!this.running || !text.trim()) return;
    this.hear = { turn, text, name: name ?? "", shown: true, hide: performance.now() + 3500 };
    this.bubbles();
  }

  hush(): void {
    this.creature.talkUntil = 0;
    this.say.shown = false;
    this.say.hide = 0;
    this.bubbles();
  }

  /** Where the creature is, as the server has it: walking from `from` to `to`, set off `elapsed` seconds ago, to do
   * `act` there; or (no `to`) standing at `from` doing `act`. Every page in the room is told the same. */
  async state(event: CharacterState): Promise<void> {
    if (!this.running) return;
    const c = this.creature;
    c.plan++;
    c.route?.done(false);
    c.route = null;
    c.expression = event.expression && EXPRESSIONS.includes(event.expression) ? event.expression : "neutral";
    c.expressionUntil = performance.now() + (event.expression_left ?? 0) * 1000;
    c.i = event.from.i;
    c.j = event.from.j;
    if (!event.to || !(event.to in PLACES)) {
      // Standing where it stopped, turned to us: the same on a page that saw it walk there and on one that did not.
      c.pose = event.act;
      c.sx = 1;
      c.back = false;
      return;
    }
    const plan = c.plan;
    if ((await this.go(event.to, event.elapsed)) && plan === c.plan) this.settle(event.to, event.act);
  }
}
