// Who is in the room, as chips: whose voice the model is hearing marked with a dot, whose microphone is muted said
// so, and this page as "you".

interface Props { id: string; members: string[]; floor: string | null; me: string | null; mutes: string[] }

export function People({ id, members, floor, me, mutes }: Props) {
  return (
    <span id={id} className="people">
      {members.length ? members.map((name, at) => (
        <span key={`${at}-${name}`} className={`person${name === floor ? " floor" : ""}${name === me ? " me" : ""}${mutes.includes(name) ? " muted" : ""}`}>
          {name}{name === me ? "（あなた）" : ""}{mutes.includes(name) && <small>ミュート中</small>}
        </span>
      )) : <span className="nobody">まだ誰もいません</span>}
    </span>
  );
}
