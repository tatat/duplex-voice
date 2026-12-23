// The room the voice lives in: a small room in three dimensions, and a round creature in it that keeps itself busy
// (tea in the kitchen, a book on the sofa) and talks from wherever it is, whatever it is doing. What it does is the
// server's to decide: this draws it, from the operations it is sent (stage.js) and when each was done.
//
// What the room and the creature are is data (plan.js, creature.js); this builds them and moves the creature.
// `do` names something to do, which is done at one place: the creature walks there, by the middle of the room unless
// the place is near, and does it. Where it is at any moment follows from the operations so far: a walk begins where
// the one before it had got to by then.

const { side: SIDE, places: PLACES, hub: HUB, near: NEAR, speed: SPEED, face: FACE, view: VIEW } = PLAN;
const WHERE = Object.fromEntries(Object.entries(PLACES).flatMap(([key, place]) => Object.keys(place.acts).map((act) => [act, key])));
const RAD = Math.PI / 180;
const still = matchMedia("(prefers-reduced-motion: reduce)").matches;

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

// The walk it is on, or has ended (from `start`, set off at `began`, to do `act` at `place`); the expression it last
// made, and when; and until when its mouth moves. Each event adds to these: nothing else is kept.
let walk, expression, talkUntil, settled;
function reset() {
  walk = { start: PLACES[WHERE[PLAN.start]], began: -1e6, place: WHERE[PLAN.start], act: PLAN.start };
  expression = { as: "", at: -1e6 };
  talkUntil = -1e6;
  settled = false; // what eases (a turn, a pose) is where it should be at once, the next time it is drawn
}
reset();

function take(event) {
  if (event.kind === "op" && event.name === "do" && event.args.what in WHERE) {
    const act = event.args.what, place = WHERE[act];
    if (event.why === "begin") walk = { start: PLACES[place], began: event.at, place, act }; // there already
    else if (place === walk.place) walk = { ...walk, act }; // something else to do where it is, or is going: the walk goes on
    else walk = { start: along(route(walk.start, walk.place), (event.at - walk.began) * SPEED), began: event.at, place, act };
  } else if (event.kind === "op" && event.name === "expression") expression = { as: event.args.as, at: event.at };
  else if (event.kind === "app" && event.name === "said") talkUntil = Math.max(talkUntil, event.at) + event.seconds;
  else if (event.kind === "app" && event.name === "hush") talkUntil = event.at;
}

// ---- Building

const paint = (color, more = {}) => new THREE.MeshLambertMaterial({ color, ...more });

// The room: the floor and the two walls behind (each seen from inside only), what is flat on them, the furniture.
// `boxes`: each thing's meshes, by its name.
function buildRoom() {
  const made = new THREE.Group(), boxes = {};
  const tall = PLAN.walls.height;
  const plane = (w, h, color) => new THREE.Mesh(new THREE.PlaneGeometry(w, h), paint(color));
  const floor = plane(SIDE, SIDE, PLAN.floor.color);
  floor.rotation.x = -Math.PI / 2;
  floor.position.set(SIDE / 2, 0, SIDE / 2);
  const right = plane(SIDE, tall, PLAN.walls.right);
  right.position.set(SIDE / 2, tall / 2, 0);
  const left = plane(SIDE, tall, PLAN.walls.left);
  left.rotation.y = Math.PI / 2;
  left.position.set(0, tall / 2, SIDE / 2);
  made.add(floor, right, left);
  const lines = [];
  for (let k = 1; k < SIDE; k++) lines.push(k, 0.004, 0, k, 0.004, SIDE, 0, 0.004, k, SIDE, 0.004, k);
  const grid = new THREE.BufferGeometry().setAttribute("position", new THREE.Float32BufferAttribute(lines, 3));
  made.add(new THREE.LineSegments(grid, new THREE.LineBasicMaterial({ color: PLAN.floor.line })));
  PLAN.flats.forEach((flat, n) => {
    const out = 0.006 * (n + 2); // each a little further off than the one before it: the later is on top
    let mesh;
    if (flat.on === "floor") {
      mesh = plane(flat.w, flat.d, flat.color);
      mesh.rotation.x = -Math.PI / 2;
      mesh.position.set(flat.i + flat.w / 2, out, flat.j + flat.d / 2);
    } else {
      mesh = plane(flat.to - flat.from, flat.hi - flat.lo, flat.color);
      const across = (flat.from + flat.to) / 2, up = (flat.lo + flat.hi) / 2;
      if (flat.on === "right") mesh.position.set(across, up, out);
      else {
        mesh.rotation.y = Math.PI / 2;
        mesh.position.set(out, up, across);
      }
    }
    made.add(mesh);
  });
  for (const [name, thing] of Object.entries(PLAN.things)) {
    boxes[name] = thing.map(([i, j, w, d, h, color, y = 0]) => {
      const mesh = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), paint(color));
      mesh.position.set(i + w / 2, y + h / 2, j + d / 2);
      made.add(mesh);
      return mesh;
    });
  }
  return { made, boxes };
}

// A few letters, as a picture that always faces the viewer.
function label(shape) {
  const canvas = document.createElement("canvas");
  canvas.width = 128;
  canvas.height = 64;
  const pen = canvas.getContext("2d");
  pen.font = "600 40px sans-serif";
  pen.textAlign = "center";
  pen.textBaseline = "middle";
  pen.fillStyle = shape.color;
  pen.fillText(shape.text, 64, 34);
  const sprite = new THREE.Sprite(new THREE.SpriteMaterial({ map: new THREE.CanvasTexture(canvas), depthTest: false }));
  sprite.scale.set(shape.size * 2.4, shape.size * 1.2, 1);
  return sprite;
}

const SOLID = {
  box: (s) => new THREE.BoxGeometry(...s.size),
  sphere: (s) => new THREE.SphereGeometry(s.r, 28, 18),
  cylinder: (s) => new THREE.CylinderGeometry(s.r, s.r, s.h, 24),
  capsule: (s) => new THREE.CapsuleGeometry(s.r, s.h - 2 * s.r, 6, 16),
  cone: (s) => new THREE.ConeGeometry(s.r, s.h, 20),
};

// The creature: a group for each part, in its parent's; and the shadow under it.
function buildCreature() {
  const root = new THREE.Group(), sized = new THREE.Group();
  sized.scale.setScalar(CREATURE.scale);
  root.add(sized);
  const made = new Map();
  for (const part of CREATURE.parts) {
    const group = new THREE.Group(), shape = part.shape;
    if (shape) {
      const solid = shape.type === "label" ? label(shape) : new THREE.Mesh(SOLID[shape.type](shape), paint(shape.color));
      if (part.off) solid.position.set(...part.off);
      if (shape.scale) solid.scale.set(...shape.scale);
      group.add(solid);
    }
    (part.parent ? made.get(part.parent).group : sized).add(group);
    made.set(part.id, { part, group });
  }
  const shadow = new THREE.Mesh(new THREE.CircleGeometry(0.5, 32), new THREE.MeshBasicMaterial({ color: 0x000000, transparent: true, opacity: 0.16, depthWrite: false }));
  shadow.rotation.x = -Math.PI / 2;
  return { root, shadow, parts: [...made.values()] };
}

const WAVE = {
  sin: (x) => Math.sin(2 * Math.PI * x),
  hop: (x) => Math.abs(Math.sin(2 * Math.PI * x)),
  blink: (x, period) => (((x % 1) + 1) % 1) * period < 0.13 ? 1 : 0,
  turn: (x) => ((x % 1) + 1) % 1,
};

// Each part where its moves put it: `held` is how much each flag holds (0..1), `t` the time. Where nothing is to
// move by itself (`still`), what swings is held where it is: a hop half up (a mouth that talks is open), the rest
// at rest.
function pose(parts, held, t) {
  for (const { part, group } of parts) {
    const turn = [...(part.rot ?? [0, 0, 0])], shift = [...(part.at ?? [0, 0, 0])], stretch = [1, 1, 1];
    let shown = part.hidden ? 0 : 1;
    for (const move of part.moves ?? []) {
      const much = held.get(move.when) ?? 0;
      if (!much) continue;
      if (move.do === "hide") shown = Math.min(shown, 1 - much);
      else if (move.do === "show") shown = Math.max(shown, much);
      else {
        const wave = !move.period ? 1 : !still ? WAVE[move.wave ?? "sin"](t / move.period, move.period) : move.wave === "hop" ? 0.5 : 0;
        const value = much * ((move.base ?? 0) + (move.amp ?? 0) * wave), axis = "xyz".indexOf(move.do.at(-1));
        if (move.do === "s") for (let k = 0; k < 3; k++) stretch[k] *= 1 + value;
        else if (move.do[0] === "r") turn[axis] += value;
        else if (move.do[0] === "s") stretch[axis] *= 1 + value;
        else shift[axis] += value;
      }
    }
    group.position.set(...shift);
    group.rotation.set(turn[0] * RAD, turn[1] * RAD, turn[2] * RAD);
    group.scale.set(...stretch.map((x) => Math.max(0.02, x)));
    group.visible = shown > 0.5;
  }
}

// ---- Drawing

let renderer;
try {
  renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
} catch {
  document.body.innerHTML = "<p>WebGL が使えないため、部屋を表示できない。</p>";
  throw new Error("no WebGL");
}
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.domElement.setAttribute("role", "img");
renderer.domElement.setAttribute("aria-label", "声の主が過ごしている部屋");
document.body.append(renderer.domElement);
const scene = new THREE.Scene();
const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 100);
scene.add(new THREE.AmbientLight(0xffffff, 2.45));
const sun = new THREE.DirectionalLight(0xffffff, 0.95);
scene.add(sun);
const room = buildRoom(), creature = buildCreature();
scene.add(room.made, creature.root, creature.shadow);
const glow = PLAN.glow && { ...PLAN.glow, mesh: room.boxes[PLAN.glow.thing][PLAN.glow.box], lit: new THREE.Color(PLAN.glow.color) };
if (glow) glow.plain = glow.mesh.material.color.clone();

// The whole room in the frame, whatever the frame's shape, looked at from the open corner.
function fit() {
  const w = innerWidth, h = innerHeight;
  if (!w || !h) return;
  renderer.setSize(w, h, false);
  const half = Math.max(VIEW.half, VIEW.wide * h / w);
  Object.assign(camera, { left: -half * w / h, right: half * w / h, top: half, bottom: -half });
  camera.updateProjectionMatrix();
  const a = VIEW.around * RAD, u = VIEW.up * RAD, far = 30, centre = new THREE.Vector3(SIDE / 2, VIEW.at, SIDE / 2);
  camera.position.set(centre.x + far * Math.cos(u) * Math.sin(a), centre.y + far * Math.sin(u), centre.z + far * Math.cos(u) * Math.cos(a));
  camera.lookAt(centre);
  sun.position.set(Math.sin(a - 30 * RAD) * 4, 9, Math.cos(a - 30 * RAD) * 4); // the lighter side is the viewer's left
}
addEventListener("resize", fit);
fit();

let last = 0, turned = 0, seat = 0;
const held = new Map();
function draw(time) {
  requestAnimationFrame(draw);
  const now = stage.now(); // (what moves by itself moves by the shared clock too)
  const at = along(route(walk.start, walk.place), (now - walk.began) * SPEED), there = PLACES[walk.place];
  const walking = !at.done, kind = walking ? null : there.acts[walk.act];
  const on = ["always", walking ? "walk" : "still", `expr:${now < expression.at + FACE ? expression.as : "neutral"}`];
  if (now < talkUntil) on.push("talk");
  if (!walking) on.push(`act:${walk.act}`);
  if (kind) on.push(`kind:${kind}`);
  // A turn, a pose and a seat are gone into and come out of, not jumped to.
  const ease = settled && !still ? Math.min(1, Math.max(0, time - last) / 1000 * 9) : 1;
  last = time;
  settled = true;
  const facing = walking ? Math.atan2(at.di, at.dj) / RAD : there.face;
  turned += ((((facing - turned) % 360) + 540) % 360 - 180) * ease; // the short way round
  seat += ((walking ? 0 : there.seat ?? 0) - seat) * ease;
  for (const flag of new Set([...held.keys(), ...on])) {
    const to = on.includes(flag) ? 1 : 0, much = held.get(flag) ?? 0;
    held.set(flag, much + (to - much) * ease);
    if (!to && held.get(flag) < 0.01) held.delete(flag);
  }
  creature.root.position.set(at.i, seat, at.j);
  creature.root.rotation.y = turned * RAD;
  creature.shadow.position.set(at.i, seat + 0.02, at.j);
  pose(creature.parts, held, now);
  if (glow) glow.mesh.material.color.copy(kind === glow.kind && !still && Math.floor(now / 0.3) % 2 ? glow.lit : glow.plain);
  renderer.render(scene, camera);
}

stage.on((event) => {
  if (event) return take(event);
  reset(); // all there has been, from the beginning (again, if the app's page says it all again)
  for (const past of stage.events) take(past);
});
requestAnimationFrame(draw);
