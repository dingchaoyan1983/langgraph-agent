import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { connectWindow, type Bridge } from "./core/agentBridge.ts";
import { EMPTY, parseManifest, type Host, type Manifest } from "./core/host.ts";

/** The host page that opened this window, if any: what it declares, and a way to call it. */
export function useHost(): Host {
  const [manifest, setManifest] = useState<Manifest>(EMPTY);
  const bridge = useRef<Bridge | null>(null);

  useEffect(() => {
    // Only a window the host page opened has an opener to talk to.
    if (!window.opener) return;
    const link = connectWindow(window.opener, { "manifest.changed": (raw) => setManifest(parseManifest(raw)) });
    bridge.current = link.bridge;
    const refresh = () => link.bridge.call("manifest.get", undefined, 3000).then((raw) => setManifest(parseManifest(raw)), () => setManifest(EMPTY));
    void refresh();
    window.addEventListener("focus", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      link.dispose();
      bridge.current = null;
    };
  }, []);

  const call = useCallback((method: string, payload?: unknown, timeoutMs?: number) => (bridge.current ? bridge.current.call(method, payload, timeoutMs) : Promise.reject(new Error("no host page is connected"))), []);
  return useMemo(() => ({ manifest, call }), [manifest, call]);
}
