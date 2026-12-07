// The room the voice lives in: a small isometric room, and a round creature in it that keeps itself busy
// (tea in the kitchen, a book on the sofa) until it is talked to. Spoken to, it turns round; speaking, it
// comes to the front with what it says in a bubble; while opus thinks behind it, it sits at the desk.
//
// The conversation reaches it through a few calls (app.js and live.js make them):
//   roomStart() / roomStop()            the conversation begins / ends
//   roomSaid(turn, text, {opus})        what the voice has said so far in a turn (the whole of it, each time)
//   roomHeard(turn, text, name)         what a person has said so far in a turn
//   roomHush()                          the voice was cut off
//   roomThinking(on)                    a question is with opus
//   roomEvent(event)                    {"go": place, "do": activity, "expression": name}: what Haiku asked for (GPT-Live)
//   roomFollow(on) / roomState(event)   in a Nova Sonic room: where the creature is, as the server has it
//
// Places and activities have names, not coordinates: whatever tells the creature what to do (the idle
// loop here, or a model through the server's tool) says "go to the desk", and the page works out the way there.

const ROOM_W = 680, ROOM_H = 400;
const TW = 56, TH = 28, OX = 340, OY = 150; // a floor tile's width and height on screen, and where tile (0, 0) is
const iso = (i, j, h = 0) => [OX + (i - j) * TW / 2, OY + (i + j) * TH / 2 - h];

// Where it can be, which way it faces there (sx: left or right; back: its back to us), what it does there, and
// the faces it can make: room.json, which the server reads too, for the tool that lets a model move it.
// So are the middle of the room, which the way from one place to another goes through, and how fast it walks:
// with them, the server and every page work out the same walk from where it began and how long ago.
let PLACES = {}, EXPRESSIONS = [], HUB = { i: 0, j: 0 }, NEAR = 0, SPEED = 1;
const roomPlan = fetch("room.json")
  .then((response) => response.json())
  .then((plan) => {
    ({ places: PLACES, hub: HUB, near: NEAR, speed: SPEED } = plan);
    EXPRESSIONS = Object.keys(plan.expressions);
  });
const SITTING = new Set(["read", "doze", "write", "research"]);

const roomSvg = (tag, attrs = {}, html = "") => {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (html) el.innerHTML = html;
  return el;
};
const poly = (points, fill, id) =>
  `<polygon${id ? ` id="${id}"` : ""} points="${points.map((q) => q.map(Math.round).join(",")).join(" ")}" fill="${fill}"/>`;
// A box standing on the floor: tiles i..i+w by j..j+d, h high, its bottom z above the floor. Colours: top, left face, right face.
function box(i, j, w, d, h, [top, left, right], z = 0, id) {
  const t = z + h;
  return poly([iso(i, j + d, z), iso(i + w, j + d, z), iso(i + w, j + d, t), iso(i, j + d, t)], left)
    + poly([iso(i + w, j + d, z), iso(i + w, j, z), iso(i + w, j, t), iso(i + w, j + d, t)], right)
    + poly([iso(i, j, t), iso(i + w, j, t), iso(i + w, j + d, t), iso(i, j + d, t)], top, id);
}

function roomScenery() {
  const WOOD = ["#C9A577", "#A0784E", "#8A6640"], BLUE = ["#A9BEDC", "#8FA7C9", "#7E97BC"], STEEL = ["#E4E1D8", "#C9C6BC", "#B4B2A9"];
  let floor = poly([iso(0, 0), iso(8, 0), iso(8, 8), iso(0, 8)], "#D9B98F");
  for (let k = 1; k < 8; k++) {
    for (const [a, b] of [[iso(k, 0), iso(k, 8)], [iso(0, k), iso(8, k)]]) {
      floor += `<line x1="${a[0]}" y1="${a[1]}" x2="${b[0]}" y2="${b[1]}" stroke="#C9A577" stroke-width="0.5"/>`;
    }
  }
  const mullion = [iso(3.7, 0, 51), iso(3.7, 0, 102)];
  const base = poly([iso(0, 0), iso(0, 8), iso(0, 8, 130), iso(0, 0, 130)], "#EADFCF")
    + poly([iso(0, 0), iso(8, 0), iso(8, 0, 130), iso(0, 0, 130)], "#F3E9DC")
    + floor
    + poly([iso(3, 0, 45), iso(4.4, 0, 45), iso(4.4, 0, 108), iso(3, 0, 108)], "#9C7B55")
    + poly([iso(3.12, 0, 51), iso(4.28, 0, 51), iso(4.28, 0, 102), iso(3.12, 0, 102)], "#BFDDF2")
    + `<line x1="${mullion[0][0]}" y1="${mullion[0][1]}" x2="${mullion[1][0]}" y2="${mullion[1][1]}" stroke="#9C7B55" stroke-width="3"/>`
    + poly([iso(0, 5, 60), iso(0, 6.3, 60), iso(0, 6.3, 100), iso(0, 5, 100)], "#FFFFFF")
    + poly([iso(0, 5.15, 66), iso(0, 6.15, 66), iso(0, 6.15, 94), iso(0, 5.15, 94)], "#97C459")
    + poly([iso(3, 4), iso(6.2, 4), iso(6.2, 7.2), iso(3, 7.2)], "#E8CFA8")
    + poly([iso(3.3, 4.3), iso(5.9, 4.3), iso(5.9, 6.9), iso(3.3, 6.9)], "#F0C9A8");
  const plant = iso(7.55, 0.45, 30);
  // The furniture, each with how deep in the room it stands (i + j of its middle): the creature is drawn between them by its own.
  const things = [
    { depth: 1.6, html: box(0, 0, 1, 2.2, 36, STEEL) + box(0.3, 0.7, 0.45, 0.45, 12, ["#F0997B", "#D85A30", "#993C1D"], 36) },
    { depth: 3.6, html: box(0, 2.8, 0.5, 1.5, 82, WOOD) + box(0.02, 2.9, 0.45, 0.25, 14, ["#D4537E", "#D4537E", "#993556"], 50)
      + box(0.02, 3.3, 0.45, 0.35, 12, ["#7F77DD", "#7F77DD", "#534AB7"], 50) + box(0.02, 3.0, 0.45, 0.5, 14, ["#5DCAA5", "#5DCAA5", "#1D9E75"], 20) },
    { depth: 6.1, html: box(0, 4.6, 1.1, 2.2, 14, BLUE) + box(0, 4.6, 0.35, 2.2, 34, BLUE) + box(0, 4.6, 1.1, 0.3, 22, BLUE)
      + box(0, 6.5, 1.1, 0.3, 22, BLUE) + box(0.45, 5.6, 0.4, 0.5, 8, ["#F5C4B3", "#F0997B", "#D85A30"], 14) },
    { depth: 6.5, html: box(5, 0, 2, 1, 26, WOOD) + box(5.55, 0.25, 0.8, 0.5, 2, ["#888780", "#5F5E5A", "#444441"], 26)
      + box(5.55, 0.2, 0.8, 0.08, 18, ["#5F5E5A", "#5F5E5A", "#444441"], 28)
      + poly([iso(5.6, 0.28, 31), iso(6.3, 0.28, 31), iso(6.3, 0.28, 44), iso(5.6, 0.28, 44)], "#888780", "room-screen") },
    { depth: 8.0, html: box(7.3, 0.2, 0.5, 0.5, 16, ["#B4B2A9", "#888780", "#5F5E5A"])
      + `<ellipse cx="${plant[0]}" cy="${plant[1] - 6}" rx="16" ry="20" fill="#639922"/><ellipse cx="${plant[0] - 6}" cy="${plant[1] - 22}" rx="10" ry="13" fill="#97C459"/>` },
  ];
  return { base, things };
}

const CREATURE = `
<ellipse class="shadow" cx="0" cy="0" rx="15" ry="5" fill="#000" opacity="0.15"/>
<g class="hop"><g class="body">
  <ellipse cx="-7" cy="-2" rx="5" ry="3" fill="#8FBF6A"/><ellipse cx="7" cy="-2" rx="5" ry="3" fill="#8FBF6A"/>
  <path d="M-20 -14 Q-21 -38 0 -39 Q21 -38 20 -14 Q19 -2 0 -2 Q-19 -2 -20 -14 Z" fill="#CDEBB5" stroke="#8FBF6A" stroke-width="1.2"/>
  <ellipse cx="-12" cy="-28" rx="5" ry="3" fill="#FFFFFF" opacity="0.6"/>
  <path class="sprout" d="M0 -39 Q1 -46 0 -50" fill="none" stroke="#639922" stroke-width="2" stroke-linecap="round"/>
  <path d="M0 -49 Q-9 -56 -12 -49 Q-6 -45 0 -49 Z" fill="#97C459"/><path d="M0 -50 Q8 -59 12 -52 Q7 -47 0 -50 Z" fill="#639922"/>
  <g class="face">
    <ellipse cx="-11" cy="-17" rx="3.5" ry="2" fill="#F4C0D1"/><ellipse cx="13" cy="-17" rx="3.5" ry="2" fill="#F4C0D1"/>
    <ellipse class="eye" cx="-5" cy="-22" rx="1.9" ry="2.8" fill="#2C2C2A"/><ellipse class="eye" cx="7" cy="-22" rx="1.9" ry="2.8" fill="#2C2C2A"/>
    <ellipse class="mouth" cx="1" cy="-15" rx="2" ry="0.8" fill="#72243E"/>
  </g>
  <rect class="book" x="9" y="-16" width="12" height="9" rx="1" fill="#D4537E" visibility="hidden"/>
  <rect class="cup" x="12" y="-15" width="8" height="8" rx="2" fill="#FFFFFF" stroke="#888780" visibility="hidden"/>
</g></g>
<text class="zzz" x="12" y="-56" font-size="13" fill="#5F5E5A" visibility="hidden">z z</text>`;

let roomEl = null, roomParts = null, roomFrame = 0, roomRunning = false;
// In a Nova Sonic room the server decides where the creature is, the same for everyone (character.py, Body), and
// this page only draws it (roomState). Elsewhere (GPT-Live, the first pipeline) the page decides by itself.
let roomFollowing = false;
// The creature: where it stands (in tiles), which way it faces, what it is doing, and what it means to do.
const creature = {
  i: 0, j: 0, sx: 1, back: false, pose: "read", here: "sofa", // put on the sofa by roomStart
  mode: "life", // life: busy with itself; talk: in a conversation; think: at the desk while opus answers;
  // away: gone to do what it said it would (the server's word), and talking from there
  route: null, plan: 0, // plan: bumped whenever what it means to do changes, so that what it was doing gives way
  talkUntil: 0, lastTalk: 0, thinking: false,
  expression: "neutral", expressionUntil: 0,
};

function roomMount() {
  roomEl = document.getElementById("room");
  const { base, things } = roomScenery();
  const svg = roomSvg("svg", { viewBox: `0 0 ${ROOM_W} ${ROOM_H}`, role: "img", "aria-label": "声の主が過ごしている部屋" });
  svg.append(roomSvg("g", {}, base));
  const stage = roomSvg("g");
  const furniture = things.map(({ depth, html }) => {
    const el = roomSvg("g", {}, html);
    stage.append(el);
    return { depth, el };
  });
  const body = roomSvg("g", {}, CREATURE);
  stage.append(body);
  svg.append(stage);
  const bubble = (cls) => {
    const el = document.createElement("div");
    el.className = `room-bubble ${cls}`;
    el.setAttribute("aria-hidden", "true"); // the log below says it all again, for a screen reader
    el.innerHTML = `<b></b><span></span>`;
    return el;
  };
  const say = bubble("say"), hear = bubble("hear");
  roomEl.replaceChildren(svg, say, hear);
  const q = (sel) => body.querySelector(sel);
  roomParts = {
    stage, furniture, body, say, hear, screen: svg.querySelector("#room-screen"),
    hop: q(".hop"), shape: q(".body"), shadow: q(".shadow"), face: q(".face"), eyes: [...body.querySelectorAll(".eye")],
    mouth: q(".mouth"), book: q(".book"), cup: q(".cup"), zzz: q(".zzz"), sprout: q(".sprout"),
    sayTurn: null, sayHide: 0, hearTurn: null, hearHide: 0,
  };
}

const roomSleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

// The way from where it stands to a place, by the middle of the room unless the place is close (as character.route).
function roomRoute(start, place) {
  const target = PLACES[place];
  const near = Math.hypot(target.i - start.i, target.j - start.j) < NEAR;
  return [{ i: start.i, j: start.j }, ...(near ? [] : [HUB]), { i: target.i, j: target.j }];
}

// Where one is, `walked` tiles along the way, which way one is heading, and whether that is the end.
function roomAlong(points, walked) {
  for (let k = 1; k < points.length; k++) {
    const a = points[k - 1], b = points[k], di = b.i - a.i, dj = b.j - a.j, length = Math.hypot(di, dj);
    if (walked < length) return { i: a.i + di * walked / length, j: a.j + dj * walked / length, di, dj, done: false };
    walked -= length;
  }
  return { ...points.at(-1), di: 0, dj: 0, done: true };
}

// Off to a place, set off `elapsed` seconds ago. Resolves true on arrival, false if something else came up first.
function roomGo(place, elapsed = 0) {
  const c = creature;
  c.route?.done(false);
  return new Promise((done) => {
    c.route = { points: roomRoute(c, place), began: performance.now() - elapsed * 1000, place, done, plan: c.plan };
    c.pose = "walk";
  });
}

function roomSettle(place, act) {
  const c = creature, at = PLACES[place];
  c.sx = at.look.sx;
  c.back = at.look.back;
  c.pose = act;
}

// Left to itself: a place, something to do there, a while, and again.
async function roomLife() {
  while (roomRunning) {
    const c = creature;
    if (c.mode !== "life" || roomFollowing) { await roomSleep(300); continue; }
    const places = Object.keys(PLACES).filter((k) => k !== c.here && Object.keys(PLACES[k].acts).length);
    const place = places[Math.floor(Math.random() * places.length)], plan = c.plan;
    if (!(await roomGo(place)) || plan !== c.plan) continue;
    const acts = Object.keys(PLACES[place].acts).filter((a) => a !== "research");
    roomSettle(place, acts[Math.floor(Math.random() * acts.length)]);
    await roomSleep(5000 + Math.random() * 6000);
  }
}

// Into the conversation: to the front, facing us. Once there it stays until the talk has been quiet a while.
async function roomComeForward() {
  const c = creature;
  c.lastTalk = performance.now();
  if (c.mode === "talk" && (c.here === "front" || c.route?.place === "front")) return;
  c.plan++;
  c.mode = "talk";
  if (c.here === "front" && !c.route) { c.pose = "face"; return; }
  if (await roomGo("front")) c.pose = "face";
}

function roomTick(t) {
  const c = creature, P = roomParts;
  if (!P) return;
  const now = performance.now();
  // Walking: where it is by the clock, from where and when it set off (not by the frame: displays differ).
  if (c.route) {
    if (c.route.plan !== c.plan) {
      c.route.done(false);
      c.route = null;
    } else {
      const at = roomAlong(c.route.points, (now - c.route.began) / 1000 * SPEED);
      c.i = at.i;
      c.j = at.j;
      if (at.done) {
        const { done, place } = c.route;
        c.route = null;
        c.here = place;
        c.pose = "stand";
        done(true);
      } else {
        c.here = null;
        if (Math.abs(at.di - at.dj) > 0.01) c.sx = at.di - at.dj > 0 ? 1 : -1;
        c.back = at.di + at.dj < -0.01;
      }
    }
  }
  // Back to its own life once the talk has been quiet a while (not while opus still has a question).
  if (!roomFollowing && c.mode !== "life" && !c.thinking && now - c.lastTalk > 15000 && now > c.talkUntil) {
    c.plan++;
    c.mode = "life";
    c.pose = "stand";
  }
  if (c.expression !== "neutral" && now > c.expressionUntil) c.expression = "neutral";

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
    eye.setAttribute("cx", (k ? 6 : -6) + off);
    eye.setAttribute("ry", eyeRy);
  });
  P.mouth.setAttribute("cx", off);
  P.mouth.setAttribute("rx", c.expression === "happy" ? 3.5 : 2);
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
  const scale = roomEl.clientWidth / ROOM_W;
  const width = P.say.offsetWidth;
  const left = Math.max(6, Math.min(roomEl.clientWidth - width - 6, x * scale - width * 0.3));
  P.say.style.left = `${left.toFixed(0)}px`;
  P.say.style.top = `${((y - 64 + bob) * scale).toFixed(0)}px`;
  if (P.sayText) {
    const spoken = roomSpoken(P.sayText, c.talkUntil, now), span = P.say.lastElementChild;
    if (span.textContent !== spoken) span.textContent = spoken;
  }
  if (P.sayHide && now > P.sayHide) { P.say.classList.remove("shown"); P.sayHide = 0; }
  if (P.hearHide && now > P.hearHide) { P.hear.classList.remove("shown"); P.hearHide = 0; }
  roomFrame = requestAnimationFrame(roomTick);
}

let roomStarts = 0; // a start still waiting for room.json gives way to a stop or a later start

async function roomStart() {
  roomStop();
  const start = roomStarts;
  await roomPlan;
  if (start !== roomStarts) return;
  if (!roomEl) roomMount();
  Object.assign(creature, { i: PLACES.sofa.i, j: PLACES.sofa.j, here: "sofa", mode: "life", route: null, thinking: false, talkUntil: 0, expression: "neutral" });
  roomSettle("sofa", "read");
  roomParts.say.classList.remove("shown");
  roomParts.hear.classList.remove("shown");
  roomRunning = true;
  roomFrame = requestAnimationFrame(roomTick);
  setTimeout(roomLife, 4000);
}

function roomStop() {
  roomStarts++;
  roomRunning = false;
  roomFollowing = false;
  creature.plan++;
  cancelAnimationFrame(roomFrame);
}

function roomBubble(el, text, name) {
  el.querySelector("b").textContent = name ?? "";
  el.querySelector("span").textContent = text;
  el.classList.add("shown");
}

// As much of what it says as has been said by `until` (when the mouth stops), and a little more: a long reply that
// comes all at once fills the bubble as it is said, and the bubble keeps its last lines, not its first.
const ROOM_CHAR_MS = 130, ROOM_AHEAD = 6;
function roomSpoken(text, until, now = performance.now()) {
  const left = Math.max(0, Math.ceil((until - now) / ROOM_CHAR_MS) - ROOM_AHEAD);
  return text.slice(0, Math.max(0, text.length - left));
}

function roomSaid(turn, text, { opus = false } = {}) {
  if (!roomRunning || !text.trim()) return;
  const P = roomParts, c = creature;
  const same = P.sayTurn === turn, added = same ? text.length - (P.sayText ?? "").length : text.length;
  P.sayTurn = turn;
  P.sayText = text;
  // The words come a phrase at a time, as the phrase begins: the mouth moves for about as long as it takes to say.
  // A new reply begins now, whatever the last one was guessed to take.
  const now = performance.now();
  c.talkUntil = (same ? Math.max(c.talkUntil, now) : now) + Math.max(0, added) * ROOM_CHAR_MS;
  roomBubble(P.say, roomSpoken(text, c.talkUntil, now)); // the rest as it is said (roomTick)
  P.say.classList.toggle("opus", opus);
  P.sayHide = c.talkUntil + 3500;
  // Words to wait by, while opus still has the question, are said from the desk; the answer, at the front.
  if (!roomFollowing && !c.thinking && c.mode !== "away") roomComeForward();
}

function roomHeard(turn, text, name) {
  if (!roomRunning || !text.trim()) return;
  const P = roomParts, c = creature;
  P.hearTurn = turn;
  roomBubble(P.hear, text, name);
  P.hearHide = performance.now() + 3500;
  c.lastTalk = performance.now();
  // Something is said: it stops what it is doing and turns to us, where it is.
  if (!roomFollowing && (c.mode === "life" || c.mode === "away")) {
    c.plan++;
    c.mode = "talk";
    c.route?.done(false);
    c.route = null;
    c.back = false;
    c.pose = "listen";
  }
}

function roomHush() {
  if (!roomParts) return;
  creature.talkUntil = 0;
  roomParts.say.classList.remove("shown");
  roomParts.sayHide = 0;
}

async function roomThinking(on) {
  const c = creature;
  if (!roomRunning || roomFollowing || on === c.thinking) return;
  c.thinking = on;
  if (!on) { c.lastTalk = performance.now(); return; } // stays at the desk until the answer is said
  c.plan++;
  c.mode = "think";
  const plan = c.plan;
  if ((await roomGo("desk")) && plan === c.plan) roomSettle("desk", "research");
}

// What the server tells it to do, by name. Unknown names are passed over.
async function roomEvent(event) {
  if (!roomRunning) return;
  const c = creature;
  if (EXPRESSIONS.includes(event.expression)) {
    c.expression = event.expression;
    c.expressionUntil = performance.now() + 4000;
  }
  // What it is doing already (asked again as the same reply goes on) is left as it is.
  const already = (c.route?.place ?? c.here) === event.go && (!event.do || c.pose === event.do || c.route);
  if (event.go in PLACES && !already) {
    c.plan++;
    c.mode = event.go === "front" ? "talk" : "away"; // not taken back by its own life, nor to the front by its next words
    c.lastTalk = performance.now();
    const plan = c.plan;
    if (!(await roomGo(event.go)) || plan !== c.plan) return;
    const acts = Object.keys(PLACES[event.go].acts);
    roomSettle(event.go, acts.includes(event.do) ? event.do : event.go === "front" ? "face" : acts[0] ?? "stand");
  } else if (event.do && c.here && event.do in PLACES[c.here].acts) {
    roomSettle(c.here, event.do);
  }
}

// From now on the server says where the creature is (a Nova Sonic room).
function roomFollow(on) {
  roomFollowing = on;
}

// Where the creature is, as the server has it: walking from `from` to `to`, set off `elapsed` seconds ago, to do
// `act` there; or (no `to`) standing at `from` doing `act`. Every page in the room is told the same.
async function roomState(event) {
  if (!roomRunning) return;
  const c = creature;
  c.plan++;
  c.route?.done(false);
  c.route = null;
  c.mode = event.mode;
  c.thinking = event.mode === "think";
  c.expression = EXPRESSIONS.includes(event.expression) ? event.expression : "neutral";
  c.expressionUntil = performance.now() + (event.expression_left ?? 0) * 1000;
  c.i = event.from.i;
  c.j = event.from.j;
  if (!(event.to in PLACES)) {
    c.here = null;
    c.pose = event.act;
    if (event.act === "listen") c.back = false;
    return;
  }
  const plan = c.plan;
  if ((await roomGo(event.to, event.elapsed)) && plan === c.plan) roomSettle(event.to, event.act);
}
