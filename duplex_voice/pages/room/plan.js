// Where the creature can be in this room (in floor tiles), which way it faces there (sx: left or right; back: its
// back to us) and what it does there; the middle of the room, which the way from one place to another goes through
// unless they are near each other; and how fast it walks (tiles a second). The definition's `do` names what is done:
// each thing is done at one place.
const PLAN = {
  places: {
    kitchen: { i: 1.5, j: 1.1, look: { sx: -1, back: true }, acts: ["tea"] },
    shelf: { i: 1.2, j: 3.55, look: { sx: -1, back: true }, acts: ["browse"] },
    sofa: { i: 1.0, j: 5.7, look: { sx: 1, back: false }, acts: ["read", "doze"] },
    window: { i: 3.7, j: 1.0, look: { sx: 1, back: true }, acts: ["look"] },
    desk: { i: 6, j: 1.55, look: { sx: 1, back: true }, acts: ["write", "research"] },
    front: { i: 5.6, j: 6.4, look: { sx: 1, back: false }, acts: ["face"] },
  },
  hub: { i: 3.6, j: 3.6 },
  near: 1.2,
  speed: 1.8,
  face: 4, // seconds a face lasts
};
