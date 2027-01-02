/** A way of holding a conversation: in a room, through the server; or with GPT-Live over WebRTC. */
export interface Engine {
  /** Open the microphone and the connection. Throws what went wrong before the conversation could begin. */
  start(): Promise<void>;
  /** The person ends the conversation: asked of the other side first where it has something to say at the end. */
  stop(): void;
  /** Let go of everything, now. */
  drop(): void;
  /** A meeting from here on, or a talk with one person again. */
  setGate?(on: boolean): void;
  /** Something the person writes to the voice. Whether it was sent: not before the conversation is reached. */
  write(text: string): boolean;
  /** A file for the conversation: offered to the room, and sent where it says. */
  attach?(file: File): void;
  /** Where a file of the conversation is read, as of now: the address that came with it may have run out. */
  link?(id: string): Promise<string>;
  /** Another microphone from here on ("": the browser's own), the conversation going on as it is. */
  setMic(device: string): void;
  /** A call in another app is given the voice and the microphone, through this device ("": none is). */
  setOutput?(device: string): void;
  /** The microphone is heard by nobody from here on, or by everyone again. */
  setMuted(on: boolean): void;
}
