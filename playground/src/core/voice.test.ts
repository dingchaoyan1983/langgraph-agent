import { describe, expect, it } from "vitest";
import { heard, peakOf, wavBytes } from "./voice.ts";

describe("wavBytes", () => {
  it("writes the samples as 16-bit mono PCM under a WAV header", () => {
    const bytes = wavBytes(Float32Array.of(0, 0.25, -0.25, 1, -1, 2), 16000);
    const view = new DataView(bytes);
    const tag = (at: number) => String.fromCharCode(...new Uint8Array(bytes, at, 4));
    expect([tag(0), tag(8), tag(12), tag(36)]).toEqual(["RIFF", "WAVE", "fmt ", "data"]);
    expect(bytes.byteLength).toBe(44 + 6 * 2);
    expect(view.getUint32(4, true)).toBe(36 + 12);
    expect([view.getUint16(20, true), view.getUint16(22, true), view.getUint32(24, true), view.getUint16(34, true)]).toEqual([1, 1, 16000, 16]);
    expect(view.getUint32(40, true)).toBe(12);
    expect([0, 1, 2, 3, 4, 5].map((i) => view.getInt16(44 + i * 2, true))).toEqual([0, 8192, -8192, 32767, -32767, 32767]);
  });
});

describe("peakOf", () => {
  it("is the loudest sample, whichever way it points", () => {
    expect(peakOf(Float32Array.of(0.1, -0.4, 0.2))).toBeCloseTo(0.4);
    expect(peakOf(new Float32Array(0))).toBe(0);
  });
});

describe("heard", () => {
  it("takes a clip that is long and loud enough, and not one that is short or flat", () => {
    expect(heard({ seconds: 2, peak: 0.2 })).toBe(true);
    expect(heard({ seconds: 0.2, peak: 0.2 })).toBe(false);
    expect(heard({ seconds: 2, peak: 0.005 })).toBe(false);
  });
});
