// Who is in the room, as chips: whose voice the model is hearing marked with a dot, and this page as "you".

export function People({ id, members, floor, me }: { id: string; members: string[]; floor: string | null; me: string | null }) {
  return (
    <span id={id} className="people">
      {members.length ? members.map((name, at) => (
        <span key={`${at}-${name}`} className={`person${name === floor ? " floor" : ""}${name === me ? " me" : ""}`}>
          {name}{name === me ? "（あなた）" : ""}
        </span>
      )) : <span className="nobody">まだ誰もいません</span>}
    </span>
  );
}
