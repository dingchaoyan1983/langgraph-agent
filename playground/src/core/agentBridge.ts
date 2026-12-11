// Shared with the host application: this file is copied there unchanged. See docs/host-bridge.md.
export const CHANNEL = "lgagent-bridge";
export const VERSION = 1;

type Base = { channel: typeof CHANNEL; v: typeof VERSION };
export type Envelope =
  | (Base & { kind: "request"; id: string; method: string; payload?: unknown })
  | (Base & { kind: "response"; id: string; ok: true; result?: unknown })
  | (Base & { kind: "response"; id: string; ok: false; error: string })
  | (Base & { kind: "notify"; method: string; payload?: unknown });

export type Handler = (payload: any) => unknown | Promise<unknown>;

export const isEnvelope = (data: unknown): data is Envelope =>
  typeof data === "object" && data !== null && (data as Base).channel === CHANNEL && (data as Base).v === VERSION;

type Waiting = { resolve: (value: unknown) => void; reject: (error: Error) => void; timer?: ReturnType<typeof setTimeout> };

/** One end of the bridge. `send` is how a message leaves; whatever arrives is handed to `receive`. */
export function createBridge(send: (message: Envelope) => void, handlers: Record<string, Handler> = {}) {
  const waiting = new Map<string, Waiting>();
  let count = 0;
  const base = { channel: CHANNEL, v: VERSION } as const;

  return {
    /** Calls a method on the other side. There is no timeout unless one is asked for: a method that waits for the user may take long. */
    call(method: string, payload?: unknown, timeoutMs?: number): Promise<unknown> {
      const id = String(++count);
      return new Promise((resolve, reject) => {
        const timer = timeoutMs
          ? setTimeout(() => {
              waiting.delete(id);
              reject(new Error(`${method} timed out`));
            }, timeoutMs)
          : undefined;
        waiting.set(id, { resolve, reject, timer });
        send({ ...base, kind: "request", id, method, payload });
      });
    },
    notify(method: string, payload?: unknown) {
      send({ ...base, kind: "notify", method, payload });
    },
    /** Takes in whatever arrived on the wire; what is not ours is ignored. */
    async receive(data: unknown): Promise<void> {
      if (!isEnvelope(data)) return;
      if (data.kind === "response") {
        const call = waiting.get(data.id);
        if (!call) return;
        waiting.delete(data.id);
        clearTimeout(call.timer);
        if (data.ok) call.resolve(data.result);
        else call.reject(new Error(data.error));
      } else if (data.kind === "notify") {
        await handlers[data.method]?.(data.payload);
      } else {
        const handler = handlers[data.method];
        if (!handler) return send({ ...base, kind: "response", id: data.id, ok: false, error: `unknown method: ${data.method}` });
        try {
          send({ ...base, kind: "response", id: data.id, ok: true, result: await handler(data.payload) });
        } catch (err) {
          send({ ...base, kind: "response", id: data.id, ok: false, error: err instanceof Error ? err.message : String(err) });
        }
      }
    },
    setHandlers(next: Record<string, Handler>) {
      handlers = next;
    },
  };
}

export type Bridge = ReturnType<typeof createBridge>;

/** A bridge over `postMessage` to another window. Whoever last wrote an envelope becomes the peer, so a reloaded page is found again when it is next written to. */
export function connectWindow(peer: Window | null, handlers: Record<string, Handler> = {}) {
  // shortcut: posts to "*" and trusts any sender, which is fine for a proof of concept; pin the origin and check the source before it goes anywhere real.
  const bridge = createBridge((message) => peer?.postMessage(message, "*"), handlers);
  const onMessage = (event: MessageEvent) => {
    if (isEnvelope(event.data) && event.source) peer = event.source as Window;
    void bridge.receive(event.data);
  };
  window.addEventListener("message", onMessage);
  return {
    bridge,
    setPeer: (next: Window | null) => {
      peer = next;
    },
    dispose: () => window.removeEventListener("message", onMessage),
  };
}
