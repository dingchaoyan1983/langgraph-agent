/** What the model gets: 16 kHz is plenty for speech, and a minute of it is under 2 MB. */
export const RATE = 16000;
export const MAX_SECONDS = 60;
const MIN_SECONDS = 0.5;
// shortcut: one fixed floor for every microphone; tune it when a real one is too quiet or too noisy.
const MIN_PEAK = 0.01;

export type Clip = { wav: Blob; seconds: number; peak: number };
/** A recording under way; `stop` ends it and gives the clip, `cancel` throws it away. */
export type Recording = { stop(): Promise<Clip>; cancel(): void };
export type Voice = { start(): Promise<Recording>; transcribe(wav: Blob): Promise<string> };

export function peakOf(samples: Float32Array): number {
  let peak = 0;
  for (const s of samples) peak = Math.max(peak, Math.abs(s));
  return peak;
}

/** Whether there is anything to send: a model asked to transcribe silence makes up a sentence. */
export const heard = (clip: Pick<Clip, "seconds" | "peak">): boolean => clip.seconds >= MIN_SECONDS && clip.peak >= MIN_PEAK;

export function wavBytes(samples: Float32Array, rate: number): ArrayBuffer {
  const bytes = samples.length * 2;
  const out = new ArrayBuffer(44 + bytes);
  const view = new DataView(out);
  const tag = (at: number, text: string) => [...text].forEach((c, i) => view.setUint8(at + i, c.charCodeAt(0)));
  tag(0, "RIFF");
  view.setUint32(4, 36 + bytes, true);
  tag(8, "WAVE");
  tag(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  tag(36, "data");
  view.setUint32(40, bytes, true);
  samples.forEach((s, i) => view.setInt16(44 + i * 2, Math.round(Math.max(-1, Math.min(1, s)) * 32767), true));
  return out;
}
