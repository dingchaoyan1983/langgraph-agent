import { useState } from "react";
import type { McpServer, NewMcpServer } from "../core/types.ts";
import { McpForm } from "./McpForm.tsx";

const LABEL: Record<McpServer["status"], string> = { connected: "已连接", idle: "未连接", needs_auth: "需授权", failed: "失败" };

export function McpPanel({
  servers,
  authorizing,
  onAuthorize,
  onComplete,
  onCancel,
  onAdd,
  onRemove,
}: {
  servers: McpServer[];
  authorizing: string[];
  onAuthorize: (name: string) => void;
  onComplete: (name: string, callbackUrl: string) => void;
  onCancel: (name: string) => void;
  onAdd: (server: NewMcpServer) => Promise<boolean>;
  onRemove: (name: string) => void;
}) {
  const [pasted, setPasted] = useState<Record<string, string>>({});
  const [adding, setAdding] = useState(false);

  return (
    <>
      {servers.length ? (
        <ul className="mcp">
          {servers.map((s) => (
            <li key={s.name} className={s.status}>
              <div className="row">
                <i className="dot" aria-hidden />
                <strong>{s.name}</strong>
                <small className="muted">{s.personal ? "个人" : "全局"}</small>
                <span className="grow" />
                <small>{LABEL[s.status]}</small>
                {s.personal && (
                  <button type="button" aria-label={`删除 ${s.name}`} onClick={() => onRemove(s.name)}>
                    删除
                  </button>
                )}
              </div>
              {s.oauth && s.status === "needs_auth" && !authorizing.includes(s.name) && (
                <button type="button" onClick={() => onAuthorize(s.name)}>
                  授权
                </button>
              )}
              {authorizing.includes(s.name) && (
                <form
                  className="paste"
                  onSubmit={(e) => {
                    e.preventDefault();
                    onComplete(s.name, pasted[s.name] ?? "");
                  }}
                >
                  <small className="muted">在新窗口里同意授权，页面会自动更新。回不来时，把浏览器最后的地址贴在这里：</small>
                  <input value={pasted[s.name] ?? ""} onChange={(e) => setPasted({ ...pasted, [s.name]: e.target.value })} placeholder="http://…/oauth/callback?code=…" />
                  <div className="row">
                    <button type="submit" disabled={!pasted[s.name]}>
                      完成
                    </button>
                    <button type="button" onClick={() => onCancel(s.name)}>
                      取消
                    </button>
                  </div>
                </form>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <p className="muted">没有可用的 MCP 服务。</p>
      )}
      {adding ? (
        <McpForm
          onSubmit={async (server) => {
            const added = await onAdd(server);
            if (added) setAdding(false);
            return added;
          }}
          onCancel={() => setAdding(false)}
        />
      ) : (
        <button type="button" onClick={() => setAdding(true)}>
          添加 MCP
        </button>
      )}
    </>
  );
}
