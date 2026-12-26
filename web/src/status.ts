// How the conversation is going, for the bar to say: put together from what is heard, what is played and whether the
// expert is being asked, each of which comes and goes by itself.

import type { StateName } from "./conversation";

const WORDS = 1200; // ms that a person's words stand for, from when they come: the next may still be on their way
const GAP = 500; // ms without a sound that are still the voice speaking: between two phrases

export class Status {
  private begun = false;
  private over = false;
  private playing = false; // the player has some of the voice left
  private paused = false;
  private asking = false; // a question is with the expert
  private heard = 0; // until when a person is taken to be speaking
  private voice = 0; // ... and the voice to be sounding, where the player does not say
  private timer: ReturnType<typeof setTimeout> | undefined;

  constructor(private tell: (state: StateName) => void) {}

  /** The session has answered: until then there is nothing to say of it. */
  begin(): void {
    this.begun = true;
    this.draw();
  }

  /** The conversation is over: nothing more is said of it. */
  end(): void {
    this.over = true;
    clearTimeout(this.timer);
  }

  /** Words of a person's have come. (The voice's say nothing of when it is heard: they come before it, or after.) */
  hears(): void {
    this.heard = performance.now() + WORDS;
    this.draw();
  }

  /** The player has something of the voice to play, or has played all it had. */
  plays(on: boolean): void {
    if (this.playing && !on) this.voice = Math.max(this.voice, performance.now() + GAP);
    this.playing = on;
    this.draw();
  }

  /** Of a voice that comes silence and all: a piece that is not silence, to be heard in `ms`. */
  sounds(ms = 0): void {
    this.voice = Math.max(this.voice, performance.now() + ms + GAP);
    this.draw();
  }

  /** The voice is held, someone having made a sound, or goes on. */
  holds(on: boolean): void {
    this.paused = on;
    this.draw();
  }

  /** The voice was cut off: what was left of it is not played. */
  cut(): void {
    this.playing = this.paused = false;
    this.voice = 0;
    this.draw();
  }

  /** A question is with the expert, or no longer is. */
  asks(on: boolean): void {
    this.asking = on;
    this.draw();
  }

  private draw(): void {
    clearTimeout(this.timer);
    if (!this.begun || this.over) return;
    const now = performance.now();
    this.tell(
      !this.paused && (this.playing || this.voice > now) ? "speaking"
        : this.paused || this.heard > now ? "hearing"
          : this.asking ? "thinking" : "idle",
    );
    const next = Math.min(...[this.voice, this.heard].filter((until) => until > now));
    if (next !== Infinity) this.timer = setTimeout(() => this.draw(), Math.ceil(next - now));
  }
}
