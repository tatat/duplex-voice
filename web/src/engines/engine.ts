/** A way of holding a conversation: this server's own pipeline, or a model that listens and speaks by itself. */
export interface Engine {
  /** Open the microphone and the connection. Throws what went wrong before the conversation could begin. */
  start(): Promise<void>;
  /** The person ends the conversation: asked of the other side first where it has something to say at the end. */
  stop(): void;
  /** Let go of everything, now. */
  drop(): void;
  /** A meeting from here on, or a talk with one person again. */
  setGate?(on: boolean): void;
  /** The microphone is heard by nobody from here on, or by everyone again. */
  setMuted(on: boolean): void;
}
