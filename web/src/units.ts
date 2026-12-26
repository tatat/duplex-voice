// The voice in units, as the room marks them: what is given to the player after a mark is that unit's, and the room
// is told when the first of it begins to be played and when the last of it has been.

/** Follows the units through the player, which knows its pushes only by their numbers (rising, one after another). */
export class Units {
  private unit = 0; // the one that is coming (0: of none)
  private opening = false; // ... and nothing of it has been given to the player yet
  private played = -1; // the last push played
  private begun = 0; // the unit last said to have begun
  private cut = 0; // the unit that was coming when the page dropped what it had, until more of it comes or it ends
  private firsts = new Map<number, number>(); // the push a unit begins with -> the unit
  private lasts = new Map<number, number>(); // a unit -> the last push of it so far
  private ends = new Map<number, number>(); // the push a unit ends with -> the unit, once it has all been given

  /** `tell`: the room is told that a unit has begun to be played, or that the page is done with it. */
  constructor(private tell: (unit: number, done: boolean) => void) {}

  private say(unit: number, done: boolean): void {
    if (!done) this.begun = unit;
    this.tell(unit, done);
  }

  /** The room's mark: what comes from here on is `unit`'s (0: of none). */
  begins(unit: number): void {
    this.unit = unit;
    this.opening = unit !== 0;
  }

  /** The room's mark: all of `unit` has come. */
  ended(unit: number): void {
    const last = this.lasts.get(unit);
    this.lasts.delete(unit);
    if (last == null) {
      // None of it came, or it was thrown away; or the page dropped all it had of it, and is done with it.
      if (this.cut === unit) this.say(unit, true);
      this.cut = 0;
      return;
    }
    if (last <= this.played) this.say(unit, true);
    else this.ends.set(last, unit);
    if (this.unit === unit) this.unit = 0;
  }

  /** What came is given to the player, as `push`. */
  given(push: number): void {
    const { unit } = this;
    if (!unit) return;
    if (this.opening) this.firsts.set(push, unit);
    this.opening = false;
    this.lasts.set(unit, push);
    if (this.cut === unit) this.cut = 0;
  }

  /** The player has begun to play `push`. */
  started(push: number): void {
    const unit = this.firsts.get(push);
    if (unit != null) this.say(unit, false);
    this.firsts.delete(push);
  }

  /** The player has played `push`. */
  done(push: number): void {
    this.played = push;
    const unit = this.ends.get(push);
    if (unit != null) this.say(unit, true);
    this.ends.delete(push);
  }

  /** What was given to the player is thrown away, as the room asked: of that, nothing more is said. */
  forget(): void {
    this.unit = this.cut = 0;
    this.clear();
  }

  /** What was given to the player is thrown away, and the room does not know (the page's own doing): it goes on
   *  sending the unit it was on, and what comes of it from here on is still its. Those that will not be played after
   *  all are said to be done with (the one still coming is not: more of it comes). */
  drop(): void {
    const { unit } = this;
    for (const of of new Set([...this.lasts.keys(), ...this.ends.values()])) if (of !== unit) this.say(of, true);
    this.opening = unit !== 0 && this.begun !== unit;
    this.cut = this.lasts.has(unit) ? unit : this.cut;
    this.clear();
  }

  private clear(): void {
    this.firsts.clear();
    this.lasts.clear();
    this.ends.clear();
  }
}
