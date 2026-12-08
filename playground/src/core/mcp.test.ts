import { describe, expect, it } from "vitest";
import { emptyDraft, newServer, parseHeaders } from "./mcp.ts";

const draft = (over = {}) => ({ ...emptyDraft, name: "web", url: " https://example.com/mcp ", ...over });

describe("parseHeaders", () => {
  it("reads one `Name: value` per line and skips blank lines", () => {
    expect(parseHeaders("Authorization: Bearer a:b\n\n  X-Team : core  \n")).toEqual({ Authorization: "Bearer a:b", "X-Team": "core" });
  });

  it("refuses a line without a name or a colon, without repeating it", () => {
    for (const text of ["no colon", ": value"]) expect(() => parseHeaders(text)).toThrow("请求头");
    expect(() => parseHeaders("secret-without-colon")).not.toThrow(/secret/);
  });
});

describe("newServer", () => {
  it("trims, and leaves out what was not filled in", () => {
    expect(newServer(draft())).toEqual({ name: "web", url: "https://example.com/mcp" });
  });

  it("carries the headers", () => {
    expect(newServer(draft({ headers: "Authorization: Bearer t" }))).toEqual({ name: "web", url: "https://example.com/mcp", headers: { Authorization: "Bearer t" } });
  });

  it("asks for OAuth with defaults, or with the settings that were filled in", () => {
    expect(newServer(draft({ oauth: true })).oauth).toBe(true);
    expect(newServer(draft({ oauth: true, scope: "read", clientId: "id", clientSecret: "s" })).oauth).toEqual({ scope: "read", client_id: "id", client_secret: "s" });
  });

  it("ignores the OAuth settings while OAuth is off", () => {
    expect(newServer(draft({ oauth: false, scope: "read" })).oauth).toBeUndefined();
  });

  it("refuses a name the engine would", () => {
    for (const name of ["", "Web", "my web", "-x"]) expect(() => newServer(draft({ name }))).toThrow("名称");
  });
});
