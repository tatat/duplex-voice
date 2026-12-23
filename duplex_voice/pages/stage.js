// The frame's end of the app, for any page shown in it: <script src="../stage.js"></script> before the page's own.
//
// The app's page sends what happens, and nothing goes back. An event is one of
//   { at, kind: "op", name, args, why }      one of the operations the page's definition has; why: "begin" (how
//                                            things were to begin with), "said" (the talk asked for it), "whim"
//                                            (chosen while nothing went on), "asked" (the expert is asked)
//   { at, kind: "app", name: "asking", on }  the expert is being asked something, or no longer is
//   { at, kind: "app", name: "said", seconds }   the voice speaks from `at` for about `seconds`
//   { at, kind: "app", name: "hush" }        the voice was cut off
//   { at, kind: "app", name: "heard" }       a person said something
// `at` is in seconds since the conversation began, and stage.now() is the present on the same clock. A page that
// comes in late is given every "op" and "asking" there has been, and the rest only from then on.
//
//   stage.events      all events so far, oldest first (it grows)
//   stage.now()       the present
//   stage.on(fn)      fn(null) once the events so far are here (at once, if they are), then fn(event) for each new one
//
// What a page draws at a time should follow from the events and that time alone: every page then shows the same.
window.stage = (() => {
  const events = [], told = [];
  let offset = 0, ready = false;
  addEventListener("message", (message) => {
    const sent = message.data;
    if (message.source !== parent || !sent || typeof sent !== "object") return;
    // The present, as the app's page has it: never set back, so that what has happened is never yet to come.
    if (typeof sent.now === "number") offset = sent.type === "init" ? sent.now - performance.now() / 1000 : Math.max(offset, sent.now - performance.now() / 1000);
    if (sent.type === "init") {
      events.length = 0;
      events.push(...sent.events);
      ready = true;
      for (const fn of told) fn(null);
    } else if (sent.type === "event" && ready) {
      events.push(sent.event);
      for (const fn of told) fn(sent.event);
    }
  });
  return {
    events,
    now: () => performance.now() / 1000 + offset,
    on: (fn) => {
      told.push(fn);
      if (ready) fn(null);
    },
  };
})();
