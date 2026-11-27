/**
 * Microphone tap for the HUD, run on the audio thread (an AudioWorklet).
 *
 * It replaces the old ScriptProcessor, which ran on the same thread as the whole HUD and woke it for every
 * 64 ms of sound, all day while the wake word is on. This one collects the samples off-thread and hands the
 * page one block at a time, the same 1024-sample blocks onAudio() already expects.
 *
 * It is not loaded by index.html: renderer.ts loads it with audioWorklet.addModule("mic-worklet.js"), and falls
 * back to the old path if that fails. Because tsc compiles every file in src, this ships with no build change.
 */

declare class AudioWorkletProcessor {
  readonly port: MessagePort;
  constructor();
}
declare function registerProcessor(name: string, processor: new () => AudioWorkletProcessor): void;

class MicTapProcessor extends AudioWorkletProcessor {
  private block = new Float32Array(1024);
  private filled = 0;

  process(inputs: Float32Array[][]): boolean {
    const channel = inputs[0]?.[0];
    if (!channel) return true;
    for (let i = 0; i < channel.length; i++) {
      this.block[this.filled++] = channel[i];
      if (this.filled === this.block.length) {
        this.port.postMessage(this.block, [this.block.buffer]);
        this.block = new Float32Array(1024);
        this.filled = 0;
      }
    }
    return true; // keep running until the node is disconnected
  }
}

registerProcessor("jarvis-mic-tap", MicTapProcessor);
