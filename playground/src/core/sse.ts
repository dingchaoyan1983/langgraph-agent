import type { WireEvent } from "./types.ts";

/**
 * Splits what has arrived of an SSE stream into its complete events and the unfinished rest.
 * The server ends lines with CRLF and sends `: ping` comments to keep the connection alive.
 */
export function parseSse(buffer: string): { events: WireEvent[]; rest: string } {
  const frames = buffer.replaceAll("\r\n", "\n").split("\n\n");
  const rest = frames.pop() ?? "";
  const events: WireEvent[] = [];
  for (const frame of frames) {
    const data = frame
      .split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).replace(/^ /, ""));
    if (data.length) events.push(JSON.parse(data.join("\n")) as WireEvent);
  }
  return { events, rest };
}
