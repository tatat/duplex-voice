# The small room (the page the app comes with)

- A room in three dimensions, drawn with three.js (the global `THREE`). Plain scripts, loaded by index.html in this
  order: `../stage.js`, `../lib/three.js`, `plan.js`, `creature.js`, `room.js`.
- definition.json: `do(what: tea | browse | read | doze | look | write | research | face)` and
  `expression(as: happy | surprised | sleepy)`.
- plan.js (`PLAN`): the room as data, in floor tiles. `floor`, `walls`, `flats` (what is flat on a wall or the floor:
  the window, a picture, the rug), `things` (the furniture, each a list of boxes), `glow` (the desk's screen
  flickers while the creature works), `places` (where each act is done, which way the creature faces there, how
  high it sits, and each act's kind), `hub`, `speed`, `view` (the camera).
- creature.js (`CREATURE`): the creature as parts hung on one another, each a shape, moved while a flag holds
  (always, walk, still, talk, kind:…, act:…, expr:…). The comment at its top says what a part and a move may be.
- room.js: builds both, works out from the events where the creature is (it walks to an act's place by `hub`) and
  what flags hold, and draws. It reads nothing but `PLAN`, `CREATURE` and `stage`.

How to change it:
- Furniture, colours, the window, the camera: plan.js. The creature's looks and how it moves: creature.js.
- Something else to do: add the act to a place in plan.js (`acts: { name: kind }`), and to definition.json
  (`do.what`'s enum, description and words; `idle` to have it chosen unasked). A new kind needs moves in
  creature.js that hold by `kind:<kind>` (or `act:<name>`).
- Another place or creature altogether can keep room.js: rewrite plan.js, creature.js and definition.json. room.js
  needs changing only for what it does not do yet (another operation than `do` and `expression`, things that move
  in the room, shapes that are not boxes).
