// The room's address, to pass on: whoever opens it comes into the same conversation.

import { useState } from "react";

export function CopyLink({ room }: { room: string }) {
  const [said, setSaid] = useState("");
  const link = `${location.origin}${location.pathname}?room=${room}`;
  async function copy() {
    let copied = (await navigator.clipboard?.writeText(link).then(() => true, () => false)) ?? false;
    if (!copied) { // not allowed here: the old way, through a selection
      const field = Object.assign(document.createElement("textarea"), { value: link });
      document.body.append(field);
      field.select();
      copied = document.execCommand("copy");
      field.remove();
    }
    setSaid(copied ? "コピーしました" : "コピーできません");
    setTimeout(() => setSaid(""), 2000);
  }
  return <button className="link copy" type="button" title={said ? link : undefined} onClick={() => void copy()}>{said || "リンクをコピー"}</button>;
}
