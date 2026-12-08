// Three screens, one at a time: signing in, the lobby before a conversation, and the conversation; under a bar
// they share. Which one is told to the stylesheet too (the body's data-screen), which shows the bar accordingly.

import { useEffect } from "react";
import { Bar } from "./components/Bar";
import { Call } from "./components/Call";
import { Lobby } from "./components/Lobby";
import { Login } from "./components/Login";
import type { Conversation } from "./conversation";
import { useStore } from "./store";

export function App({ c }: { c: Conversation }) {
  const view = useStore(c.store);
  const screen = view.signIn ? "login" : view.inCall ? "call" : view.setup || view.failed ? "lobby" : "loading";
  useEffect(() => {
    document.body.dataset.screen = screen;
  }, [screen]);
  return (
    <>
      <Bar c={c} view={view} />
      {screen === "login" && <Login signIn={view.signIn!} />}
      {screen === "lobby" && <Lobby c={c} view={view} />}
      {screen === "call" && <Call c={c} view={view} />}
    </>
  );
}
