import { RATE, peakOf, wavBytes, type Clip, type Recording } from "./voice.ts";

const TYPES = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"];

export const canRecord = (): boolean => typeof MediaRecorder !== "undefined" && typeof navigator !== "undefined" && !!navigator.mediaDevices?.getUserMedia;

/** What the model can take: the recording decoded, mixed down and resampled to 16 kHz mono, written as WAV. */
async function toClip(recorded: Blob): Promise<Clip> {
  const context = new AudioContext();
  try {
    const decoded = await context.decodeAudioData(await recorded.arrayBuffer());
    const offline = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * RATE)), RATE);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start();
    const samples = (await offline.startRendering()).getChannelData(0);
    return { wav: new Blob([wavBytes(samples, RATE)], { type: "audio/wav" }), seconds: decoded.duration, peak: peakOf(samples) };
  } finally {
    void context.close();
  }
}

/** Starts the microphone at once: a browser only asks for permission inside the click that began it. */
export async function startRecording(): Promise<Recording> {
  const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  const release = () => stream.getTracks().forEach((track) => track.stop());
  const chunks: Blob[] = [];
  let recorder: MediaRecorder;
  try {
    const mimeType = TYPES.find((type) => MediaRecorder.isTypeSupported(type));
    recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined);
    recorder.ondataavailable = (e) => {
      if (e.data.size) chunks.push(e.data);
    };
    recorder.start();
  } catch (err) {
    release(); // the microphone is already open, and nobody else holds the stream
    throw err;
  }
  return {
    stop: () =>
      new Promise<Clip>((resolve, reject) => {
        const done = () => {
          release();
          toClip(new Blob(chunks, { type: recorder.mimeType })).then(resolve, reject);
        };
        // A recorder whose device went away has stopped by itself, and `stop()` on it throws.
        if (recorder.state === "inactive") return done();
        recorder.onstop = done;
        recorder.stop();
      }),
    cancel: () => {
      recorder.onstop = release;
      if (recorder.state === "inactive") release();
      else recorder.stop();
    },
  };
}
