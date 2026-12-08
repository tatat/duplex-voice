import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import { Conversation } from "./conversation";
import "./style.css";

const conversation = new Conversation();
void conversation.open();
createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App c={conversation} />
  </StrictMode>,
);
