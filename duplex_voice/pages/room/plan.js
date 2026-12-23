// The room, as what room.js draws and walks the creature through. Lengths are in floor tiles: i runs along the
// right-hand wall (x), j along the left-hand one (z), heights go up from the floor (y). The room is `side` tiles
// square and is looked at from its open corner (i = j = side).
const WOOD = "#C9A577", BLUE = "#A9BEDC";
const PLAN = {
  side: 8,
  floor: { color: "#D9B98F", line: "#C9A577" },
  walls: { left: "#EADFCF", right: "#F3E9DC", height: 3.8 }, // left: at i = 0; right: at j = 0
  // What is flat on a wall (from..to along it, lo..hi above the floor) or on the floor (i, j, w by d): the later on top.
  flats: [
    { on: "right", from: 3, to: 4.4, lo: 1.3, hi: 3.2, color: "#9C7B55" }, // the window: its frame,
    { on: "right", from: 3.12, to: 4.28, lo: 1.5, hi: 3.0, color: "#BFDDF2" }, // the sky,
    { on: "right", from: 3.67, to: 3.73, lo: 1.5, hi: 3.0, color: "#9C7B55" }, // and the bar down its middle
    { on: "left", from: 5, to: 6.3, lo: 1.75, hi: 2.95, color: "#FFFFFF" }, // a picture
    { on: "left", from: 5.15, to: 6.15, lo: 1.95, hi: 2.75, color: "#97C459" },
    { on: "floor", i: 3, j: 4, w: 3.2, d: 3.2, color: "#E8CFA8" }, // a rug
    { on: "floor", i: 3.3, j: 4.3, w: 2.6, d: 2.6, color: "#F0C9A8" },
  ],
  // The furniture, each a few boxes: [i, j, w (along i), d (along j), h, colour, y of its bottom (0: on the floor)].
  things: {
    kitchen: [[0, 0, 1, 2.2, 1.05, "#E4E1D8"], [0.3, 0.7, 0.45, 0.45, 0.35, "#F0997B", 1.05]],
    bookshelf: [
      [0, 2.8, 0.08, 1.5, 2.3, WOOD], [0.08, 2.8, 0.42, 0.08, 2.3, WOOD], [0.08, 4.22, 0.42, 0.08, 2.3, WOOD],
      [0.08, 2.88, 0.42, 1.34, 0.12, WOOD], [0.1, 3.0, 0.35, 0.5, 0.4, "#5DCAA5", 0.12],
      [0.08, 2.88, 0.42, 1.34, 0.12, WOOD, 0.76], [0.1, 3.5, 0.35, 0.4, 0.47, "#F0997B", 0.88],
      [0.08, 2.88, 0.42, 1.34, 0.12, WOOD, 1.53], [0.1, 2.95, 0.35, 0.25, 0.4, "#D4537E", 1.65], [0.1, 3.3, 0.35, 0.35, 0.35, "#7F77DD", 1.65],
      [0, 2.8, 0.5, 1.5, 0.12, WOOD, 2.3],
    ],
    sofa: [
      [0, 4.6, 0.35, 2.2, 1.0, BLUE], [0.35, 4.6, 1.0, 0.3, 0.65, BLUE], [0.35, 4.9, 1.0, 1.6, 0.41, BLUE],
      [0.45, 6.0, 0.4, 0.45, 0.2, "#F0997B", 0.41], [0.35, 6.5, 1.0, 0.3, 0.65, BLUE],
    ],
    desk: [[5, 0, 2, 1, 0.76, WOOD], [5.55, 0.25, 0.8, 0.5, 0.06, "#5F5E5A", 0.76], [5.55, 0.2, 0.8, 0.08, 0.53, "#6E8FB5", 0.82]],
    plant: [[7.3, 0.2, 0.5, 0.5, 0.47, "#B4B2A9"], [7.34, 0.24, 0.42, 0.42, 0.76, "#639922", 0.47], [7.42, 0.32, 0.26, 0.26, 0.41, "#97C459", 1.23]],
  },
  // A box that flickers to another colour while the creature does something of a kind: the desk's screen.
  glow: { thing: "desk", box: 2, kind: "work", color: "#9CC4EE" },
  // Where the creature can be: where it stands (i, j), which way it faces there in degrees (0: towards +j, 90:
  // towards +i, 45: towards the viewer), how high it sits (seat), and what it does there. Each value of the
  // definition's do.what is done at one place; its kind is a flag the creature's parts move by (creature.js).
  places: {
    kitchen: { i: 1.7, j: 1.1, face: 270, acts: { tea: "drink" } },
    shelf: { i: 1.3, j: 3.55, face: 270, acts: { browse: "read" } },
    sofa: { i: 0.95, j: 5.5, face: 90, seat: 0.41, acts: { read: "read", doze: "sleep" } },
    window: { i: 3.7, j: 1.0, face: 180, acts: { look: "watch" } },
    desk: { i: 6, j: 1.7, face: 180, acts: { write: "work", research: "work" } },
    front: { i: 5.6, j: 6.4, face: 45, acts: { face: null } },
  },
  start: "read", // what it is doing before anything has been done
  hub: { i: 3.6, j: 3.6 }, // the way from one place to another goes through here, unless they are near each other
  near: 1.2,
  speed: 1.8, // tiles a second
  face: 4, // seconds an expression lasts
  // Where the room is looked at from, in degrees; the height of the point in its middle that is looked at; and how
  // much is seen: half the height in tiles, and at least half this width.
  view: { around: 45, up: 30, at: 1.9, half: 4.9, wide: 6.1 },
};
