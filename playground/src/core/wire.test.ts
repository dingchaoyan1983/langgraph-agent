import { readUIMessageStream, type UIMessage, type UIMessageChunk } from "ai";
import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";

const chunks = readFileSync(new URL("./fixtures/wire.sse", import.meta.url), "utf8")
  .split(/\r?\n\r?\n/)
  .filter((frame) => frame.startsWith("data: ") && frame !== "data: [DONE]")
  .map((frame) => JSON.parse(frame.slice("data: ".length)) as UIMessageChunk);

describe("the encoder's frames under the AI SDK's stream reader", () => {
  it("reads them into the reply the chat shows", async () => {
    const stream = new ReadableStream<UIMessageChunk>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(chunk);
        controller.close();
      },
    });
    let reply: UIMessage | undefined;
    for await (const message of readUIMessageStream({ stream })) reply = message;
    const parts = (reply?.parts ?? []) as any[];
    expect(parts).toContainEqual(expect.objectContaining({ type: "reasoning", text: "hmm" }));
    expect(parts).toContainEqual(expect.objectContaining({ type: "text", text: "sum=5" }));
    expect(parts).toContainEqual(
      expect.objectContaining({ type: "tool-add", toolCallId: "c1", state: "output-available", output: "5" }),
    );
  });
});
