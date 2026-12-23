// The room the voice lives in: a small isometric room, and a round creature in it that keeps itself busy (tea in the
// kitchen, a book on the sofa) and talks from wherever it is, whatever it is doing. What it does is the server's to
// decide: this draws it, from the operations it is sent (stage.js) and when each was done.
//
// `do` names something to do, which is done at one place (plan.js): the creature walks there, by the middle of the
// room unless the place is near, and does it. Where it is at any moment follows from the operations so far: a walk
// begins where the one before it had got to by then.

const ROOM_W = 680, ROOM_H = 400;
const TW = 56, TH = 28, OX = 340, OY = 150; // a floor tile's width and height on screen, and where tile (0, 0) is
const { places: PLACES, hub: HUB, near: NEAR, speed: SPEED, face: FACE } = PLAN;
const WHERE = Object.fromEntries(Object.entries(PLACES).flatMap(([key, place]) => place.acts.map((act) => [act, key])));
const SITTING = new Set(["read", "doze", "write", "research"]);

// Where tile (i, j) is on screen, h above the floor.
const iso = (i, j, h = 0) => [OX + (i - j) * TW / 2, OY + (i + j) * TH / 2 - h];

function svg(tag, attrs = {}, html = "") {
  const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (html) el.innerHTML = html;
  return el;
}

const poly = (points, fill, id) =>
  `<polygon${id ? ` id="${id}"` : ""} points="${points.map((q) => q.map(Math.round).join(",")).join(" ")}" fill="${fill}"/>`;

// A box standing on the floor: tiles i..i+w by j..j+d, h high, its bottom z above the floor. Colours: top, left face, right face.
function box(i, j, w, d, h, [top, left, right], z = 0, id) {
  const t = z + h;
  return poly([iso(i, j + d, z), iso(i + w, j + d, z), iso(i + w, j + d, t), iso(i, j + d, t)], left)
    + poly([iso(i + w, j + d, z), iso(i + w, j, z), iso(i + w, j, t), iso(i + w, j + d, t)], right)
    + poly([iso(i, j, t), iso(i + w, j, t), iso(i + w, j + d, t), iso(i, j + d, t)], top, id);
}

// The room without the creature, and the furniture, each with how deep in the room it stands.
function scenery() {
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
    // The boxes of one piece of furniture do not run into each other, and are listed from the back of the room to the front.
    { depth: 3.6, html: box(0, 2.8, 0.08, 1.5, 78, WOOD) + box(0.08, 2.8, 0.42, 0.08, 78, WOOD)
      + box(0.08, 2.88, 0.42, 1.34, 4, WOOD) + box(0.1, 3.0, 0.35, 0.5, 14, ["#5DCAA5", "#5DCAA5", "#1D9E75"], 4)
      + box(0.08, 2.88, 0.42, 1.34, 4, WOOD, 26) + box(0.1, 3.5, 0.35, 0.4, 16, ["#F5C4B3", "#F0997B", "#D85A30"], 30)
      + box(0.08, 2.88, 0.42, 1.34, 4, WOOD, 52) + box(0.1, 2.95, 0.35, 0.25, 14, ["#D4537E", "#D4537E", "#993556"], 56)
      + box(0.1, 3.3, 0.35, 0.35, 12, ["#7F77DD", "#7F77DD", "#534AB7"], 56)
      + box(0.08, 4.22, 0.42, 0.08, 78, WOOD) + box(0, 2.8, 0.5, 1.5, 4, WOOD, 78) },
    { depth: 6.1, html: box(0, 4.6, 0.35, 2.2, 34, BLUE) + box(0.35, 4.6, 0.75, 0.3, 22, BLUE) + box(0.35, 4.9, 0.75, 1.6, 14, BLUE)
      + box(0.45, 5.6, 0.4, 0.5, 8, ["#F5C4B3", "#F0997B", "#D85A30"], 14) + box(0.35, 6.5, 0.75, 0.3, 22, BLUE) },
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

// ---- Where it is, from what has been done

// The way from where it stands to a place, by the middle of the room unless the place is close.
function route(start, place) {
  const target = PLACES[place];
  const near = Math.hypot(target.i - start.i, target.j - start.j) < NEAR;
  return [{ i: start.i, j: start.j }, ...(near ? [] : [HUB]), { i: target.i, j: target.j }];
}

// Where one is, `walked` tiles along the way, which way one is heading, and whether that is the end.
function along(points, walked) {
  walked = Math.max(0, walked);
  for (let k = 1; k < points.length; k++) {
    const a = points[k - 1], b = points[k], di = b.i - a.i, dj = b.j - a.j, length = Math.hypot(di, dj);
    if (walked < length) return { i: a.i + di * walked / length, j: a.j + dj * walked / length, di, dj, done: false };
    walked -= length;
  }
  return { ...points.at(-1), di: 0, dj: 0, done: true };
}

// The walk it is on, or has ended (from `start`, set off at `began`, to do `act` at `place`); the face it last made,
// and when; and until when its mouth moves. Each event adds to these: nothing else is kept.
const START = "read"; // before anything is done: on the sofa, with a book
let walk, face, talkUntil;
function reset() {
  walk = { start: PLACES[WHERE[START]], began: -1e6, place: WHERE[START], act: START };
  face = { as: "", at: -1e6 };
  talkUntil = -1e6;
}
reset();

function take(event) {
  if (event.kind === "op" && event.name === "do" && event.args.what in WHERE) {
    const act = event.args.what, place = WHERE[act];
    if (event.why === "begin") walk = { start: PLACES[place], began: event.at, place, act }; // there already
    else if (place === walk.place) walk = { ...walk, act }; // something else to do where it is, or is going: the walk goes on
    else walk = { start: along(route(walk.start, walk.place), (event.at - walk.began) * SPEED), began: event.at, place, act };
  } else if (event.kind === "op" && event.name === "expression") face = { as: event.args.as, at: event.at };
  else if (event.kind === "app" && event.name === "said") talkUntil = Math.max(talkUntil, event.at) + event.seconds;
  else if (event.kind === "app" && event.name === "hush") talkUntil = event.at;
}

// ---- Drawing

const { base, things } = scenery();
const root = svg("svg", { viewBox: `0 0 ${ROOM_W} ${ROOM_H}`, role: "img", "aria-label": "声の主が過ごしている部屋" });
root.append(svg("g", {}, base));
const floor = svg("g");
const furniture = things.map(({ depth, html }) => ({ depth, el: floor.appendChild(svg("g", {}, html)) }));
const body = floor.appendChild(svg("g", {}, CREATURE));
root.append(floor);
document.body.append(root);
const q = (selector) => body.querySelector(selector);
const P = {
  screen: root.querySelector("#room-screen"), hop: q(".hop"), shape: q(".body"), shadow: q(".shadow"), face: q(".face"),
  eyes: [...body.querySelectorAll(".eye")], mouth: q(".mouth"), book: q(".book"), cup: q(".cup"), zzz: q(".zzz"), sprout: q(".sprout"),
};

function draw() {
  requestAnimationFrame(draw);
  const now = stage.now(), t = now * 1000; // (what moves by itself moves by the shared clock too)
  const at = along(route(walk.start, walk.place), (now - walk.began) * SPEED), there = PLACES[walk.place];
  const pose = at.done ? walk.act : "walk";
  let sx = there.look.sx, back = there.look.back;
  if (!at.done) {
    sx = Math.abs(at.di - at.dj) > 0.01 ? (at.di - at.dj > 0 ? 1 : -1) : 1;
    back = at.di + at.dj < -0.01;
  }
  const expression = now < face.at + FACE ? face.as : "neutral";
  const [x, y] = iso(at.i, at.j);
  const talking = now < talkUntil;
  const front = pose === "face";
  back = !front && back;
  let bob = 0, squash = 1 + 0.025 * Math.sin(t / 500);
  if (pose === "walk") {
    const s = Math.abs(Math.sin(t / 130));
    bob = -s * 9;
    squash = 0.86 + 0.2 * s;
  } else if (SITTING.has(pose)) squash = 0.9 + 0.02 * Math.sin(t / (pose === "doze" ? 900 : 500));
  else if (talking) squash = 1 + 0.04 * Math.abs(Math.sin(t / 140));
  if (expression === "surprised") bob -= 4;
  body.setAttribute("transform", `translate(${x.toFixed(1)},${y.toFixed(1)})`);
  P.hop.setAttribute("transform", `translate(0,${bob.toFixed(1)})`);
  P.shape.setAttribute("transform", `scale(${((front ? 1 : sx) / Math.sqrt(squash)).toFixed(3)},${squash.toFixed(3)})`);
  P.shadow.setAttribute("rx", (15 + bob * 0.5).toFixed(1));
  P.face.setAttribute("visibility", back ? "hidden" : "visible");
  const off = front ? 0 : 3;
  const sleepy = pose === "doze" || expression === "sleepy", blink = ((t % 3400) + 3400) % 3400 < 130;
  const eyeRy = sleepy || blink ? 0.5 : expression === "happy" ? 1.1 : expression === "surprised" ? 3.4 : 2.8;
  P.eyes.forEach((eye, k) => {
    eye.setAttribute("cx", String((k ? 6 : -6) + off));
    eye.setAttribute("ry", String(eyeRy));
  });
  P.mouth.setAttribute("cx", String(off));
  P.mouth.setAttribute("rx", String(expression === "happy" ? 3.5 : 2));
  P.mouth.setAttribute("ry", (talking ? 1 + Math.abs(Math.sin(t / 90)) * 2.6 : expression === "surprised" ? 2.4 : expression === "happy" ? 1.6 : 0.8).toFixed(1));
  P.book.setAttribute("visibility", pose === "read" || pose === "browse" ? "visible" : "hidden");
  P.cup.setAttribute("visibility", pose === "tea" ? "visible" : "hidden");
  P.zzz.setAttribute("visibility", pose === "doze" ? "visible" : "hidden");
  P.sprout.setAttribute("d", `M0 -39 Q${(1 + Math.sin(t / 400) * 2).toFixed(1)} -46 0 -50`);
  P.screen.setAttribute("fill", (pose === "research" || pose === "write") && Math.floor(t / 300) % 2 ? "#85B7EB" : "#888780");
  // Drawn in front of what stands behind it, and behind what stands in front.
  const depth = at.i + at.j, next = furniture.find((f) => f.depth > depth)?.el ?? null;
  if (body.nextSibling !== next) floor.insertBefore(body, next);
}

stage.on((event) => {
  if (event) return take(event);
  reset(); // all there has been, from the beginning (again, if the app's page says it all again)
  for (const past of stage.events) take(past);
});
requestAnimationFrame(draw);
