// Who is in the room, as chips: whose voice the model is hearing marked with a dot, whose microphone is muted said
// so, and this page as "you". In the conversation, each of the others has a switch for whether their voice is played
// here (`voices`).

/** Whose voices are played here: who each one is and the number their voice comes marked with (in the order of the
 *  names), which of them this page is, and which are second inputs of its own (never played here), those left out, and what changes that. */
export interface Voices { ids: string[]; numbers: number[]; mine: string | null; extras: string[]; hushed: string[]; hush: (id: string, on: boolean) => void }

interface Props { id: string; members: string[]; floor: string | null; me: string | null; mutes: string[]; voices?: Voices }

export function People({ id, members, floor, me, mutes, voices }: Props) {
  return (
    <span id={id} className="people">
      {members.length ? members.map((name, at) => {
        const who = voices?.ids[at], off = who != null && voices!.hushed.includes(who);
        const self = voices ? who === voices.mine : name === me; // by who it is, where that is known: names may be the same
        return (
          <span key={who ?? `${at}-${name}`} className={`person${name === floor ? " floor" : ""}${self ? " me" : ""}${mutes.includes(name) ? " muted" : ""}`}>
            {name}{self ? "（あなた）" : ""}{mutes.includes(name) && <small>ミュート中</small>}
            {voices && who != null && !self && !voices.extras.includes(who) && voices.numbers[at]! > 0 && (
              <button type="button" className="hush" aria-pressed={!off} aria-label={`${name} の声を再生する`} onClick={() => voices.hush(who, !off)}>
                {off ? "声オフ" : "声オン"}
              </button>
            )}
          </span>
        );
      }) : <span className="nobody">まだ誰もいません</span>}
    </span>
  );
}
