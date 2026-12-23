// The creature, as what room.js builds and moves: parts, each hung on another (`parent`; none: on the creature
// itself, whose origin is on the floor under it). Lengths are in the creature's own units (`scale` tiles each);
// x is to its left as seen from the front, y up, z forward (its face is on +z).
//   at: where the part's origin is in its parent; rot: how it is turned there, in degrees; off: where its shape is
//   from its origin (so that it turns and stretches about the origin); hidden: not shown unless a move shows it
//   shape: { type: "sphere", r } | { type: "box", size: [x, y, z] } | { type: "cylinder" | "cone", r, h } |
//          { type: "capsule", r, h } | { type: "label", text, size }, each with color and optionally scale: [x, y, z]
//   moves: while a flag holds (`when`), `do` to the part by `amp` (plus `base`), swung by `wave` every `period`
//          seconds where there is one: rx ry rz (turn, degrees), x y z (shift), sx sy sz s (stretch, as a
//          fraction), show, hide. Waves: sin, hop (|sin|), blink (for a moment once a period), turn (0..1).
// The flags: always; walk or still; talk (its voice is speaking); kind:<kind> (what it is doing where it has got
// to: plan.js); act:<act> (the same, by the definition's name for it); expr:<happy|surprised|sleepy|neutral>.
const BLINK = { when: "always", do: "sy", amp: -0.9, wave: "blink", period: 3.4 };
const ASLEEP = { when: "kind:sleep", do: "sy", amp: -0.85 };
const DARK = "#2C2C2A";
const CREATURE = {
  scale: 0.03,
  parts: [
    { id: "hop", moves: [{ when: "walk", do: "y", amp: 5, wave: "hop", period: 0.7 }, { when: "expr:surprised", do: "y", amp: 4 }] },
    { id: "footL", parent: "hop", at: [-7, 2.5, 4], shape: { type: "sphere", r: 5, scale: [1, 0.5, 1.4], color: "#8FBF6A" } },
    { id: "footR", parent: "hop", at: [7, 2.5, 4], shape: { type: "sphere", r: 5, scale: [1, 0.5, 1.4], color: "#8FBF6A" } },
    { id: "body", parent: "hop", at: [0, 2, 0], off: [0, 18, 0], shape: { type: "sphere", r: 20, scale: [1, 0.93, 0.9], color: "#CDEBB5" },
      moves: [
        { when: "still", do: "sy", amp: 0.03, period: 2.6 }, { when: "walk", do: "sy", amp: 0.07, period: 0.35 },
        { when: "talk", do: "sy", amp: 0.04, wave: "hop", period: 0.56 }, { when: "kind:sleep", do: "sy", amp: -0.12 },
        { when: "kind:work", do: "rx", amp: 8 }, { when: "kind:watch", do: "rx", amp: -8 },
      ] },
    { id: "sprout", parent: "body", at: [0, 36, 0], off: [0, 5.5, 0], shape: { type: "cylinder", r: 1, h: 11, color: "#639922" },
      moves: [{ when: "always", do: "rz", amp: 8, period: 2.5 }, { when: "expr:surprised", do: "sy", amp: 0.5 }] },
    { id: "leafL", parent: "sprout", at: [-5.5, 11, 0], rot: [0, 0, 24], shape: { type: "sphere", r: 6, scale: [1, 0.3, 0.6], color: "#97C459" } },
    { id: "leafR", parent: "sprout", at: [5.5, 12, 0], rot: [0, 0, -28], shape: { type: "sphere", r: 6, scale: [1, 0.3, 0.6], color: "#639922" } },
    { id: "cheekL", parent: "body", at: [-12, 15, 12.6], shape: { type: "sphere", r: 3.5, scale: [1, 0.6, 0.35], color: "#F4C0D1" } },
    { id: "cheekR", parent: "body", at: [12, 15, 12.6], shape: { type: "sphere", r: 3.5, scale: [1, 0.6, 0.35], color: "#F4C0D1" } },
    { id: "eyeL", parent: "body", at: [-6, 21, 16.4], shape: { type: "sphere", r: 2.8, scale: [0.7, 1, 0.4], color: DARK },
      moves: [BLINK, ASLEEP, { when: "expr:sleepy", do: "sy", amp: -0.5 }, { when: "expr:happy", do: "sy", amp: -0.55 }, { when: "expr:surprised", do: "sy", amp: 0.35 }] },
    { id: "eyeR", parent: "body", at: [6, 21, 16.4], shape: { type: "sphere", r: 2.8, scale: [0.7, 1, 0.4], color: DARK },
      moves: [BLINK, ASLEEP, { when: "expr:sleepy", do: "sy", amp: -0.5 }, { when: "expr:happy", do: "sy", amp: -0.55 }, { when: "expr:surprised", do: "sy", amp: 0.35 }] },
    { id: "mouth", parent: "body", at: [0, 14, 17.2], shape: { type: "sphere", r: 2, scale: [1, 0.45, 0.4], color: "#72243E" },
      moves: [{ when: "talk", do: "sy", amp: 2.4, wave: "hop", period: 0.36 }, { when: "expr:happy", do: "sx", amp: 0.8 }, { when: "expr:surprised", do: "sy", amp: 1.6 }] },
    { id: "book", parent: "hop", at: [10, 13, 20], rot: [-20, 0, 0], hidden: true, shape: { type: "box", size: [12, 9, 2], color: "#D4537E" }, moves: [{ when: "kind:read", do: "show" }] },
    { id: "cup", parent: "hop", at: [11, 13, 20], hidden: true, shape: { type: "cylinder", r: 4, h: 8, color: "#FFFFFF" }, moves: [{ when: "kind:drink", do: "show" }] },
    { id: "zzz", at: [14, 50, 8], hidden: true, shape: { type: "label", text: "z z", size: 13, color: "#5F5E5A" }, moves: [{ when: "kind:sleep", do: "show" }, { when: "always", do: "y", amp: 2, period: 2 }] },
  ],
};
