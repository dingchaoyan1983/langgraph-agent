// A stand-in for `lgagent serve` that streams a big reply, so the page can be measured without a model.
import { createServer } from "node:http";

const port = Number(process.argv[2] ?? 8765);
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const sse = (frame) => `data: ${typeof frame === "string" ? frame : JSON.stringify(frame)}\n\n`;
const json = (res, body) => {
  res.writeHead(200, { "content-type": "application/json" });
  res.end(JSON.stringify(body));
};

const essay = Array.from({ length: 600 }, (_, i) => `## Section ${i}\n\nParagraph with **bold**, \`code\` and a [link](https://example.com/${i}).\n\n`).join("");

async function stream(res, scenario) {
  res.writeHead(200, { "content-type": "text/event-stream", "x-vercel-ai-ui-message-stream": "v1", "cache-control": "no-cache" });
  const send = (frame) => new Promise((resolve) => (res.write(sse(frame)) ? resolve() : res.once("drain", resolve)));
  await send({ type: "start", messageId: "a-1" });
  if (scenario === "tools") {
    for (let i = 0; i < 40; i++) {
      const id = `c${i}`;
      await send({ type: "start-step" });
      await send({ type: "tool-input-start", toolCallId: id, toolName: "write_file" });
      await send({ type: "tool-input-available", toolCallId: id, toolName: "write_file", input: { path: `f${i}.txt`, content: "x".repeat(50_000) }, providerMetadata: { lgagent: { kind: "builtin" } } });
      await send({ type: "tool-output-available", toolCallId: id, output: "y".repeat(100_000) });
      await send({ type: "finish-step" });
      await sleep(20);
    }
  } else {
    await send({ type: "start-step" });
    await send({ type: "text-start", id: "t" });
    for (let at = 0; at < essay.length; at += 12) {
      await send({ type: "text-delta", id: "t", delta: essay.slice(at, at + 12) });
      await sleep(1);
    }
    await send({ type: "text-end", id: "t" });
    await send({ type: "finish-step" });
  }
  await send({ type: "finish", finishReason: "stop" });
  res.end(sse("[DONE]"));
}

createServer(async (req, res) => {
  const url = new URL(req.url, "http://x");
  if (req.method === "GET" && url.pathname === "/sessions") return json(res, { sessions: [], next_cursor: null });
  if (req.method === "GET" && url.pathname === "/mcp") return json(res, { servers: [] });
  if (req.method === "POST" && url.pathname.endsWith("/chat")) {
    let body = "";
    for await (const chunk of req) body += chunk;
    const asked = JSON.parse(body).messages?.[0]?.parts?.[0]?.text ?? "long";
    return stream(res, asked.trim() === "tools" ? "tools" : "long");
  }
  res.writeHead(404).end();
}).listen(port, "127.0.0.1", () => console.log(`mock engine on ${port}`));
