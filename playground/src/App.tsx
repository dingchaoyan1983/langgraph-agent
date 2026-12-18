import { useEffect, useState } from "react";
import { Conversation } from "./components/Conversation.tsx";
import { KnowledgePanel } from "./components/KnowledgePanel.tsx";
import { McpPanel } from "./components/McpPanel.tsx";
import { SessionList } from "./components/SessionList.tsx";
import type { SessionInfo } from "./core/types.ts";
import { api, chat, link, USER_ID, useChatState, voice } from "./useChat.ts";
import { useHost } from "./useHost.ts";

/** Opens the authorization page in a window made inside the click, which is the only time a browser allows it. */
function authorizeInWindow(name: string) {
  const popup = window.open("about:blank", "_blank");
  if (popup) popup.document.body.textContent = "正在连接授权服务器…";
  let opened = false;
  void chat
    .authorize(name, (url) => {
      if (!/^https?:/i.test(url)) return;
      opened = true;
      if (popup) {
        popup.opener = null; // the authorization page is somebody else's: it must not reach back to this page
        popup.location.href = url;
      } else window.open(url, "_blank", "noopener");
    })
    .finally(() => {
      if (!opened) popup?.close();
    });
}

export function App() {
  const state = useChatState();
  const host = useHost();
  const [userDraft, setUserDraft] = useState(state.user);
  const [running, setRunning] = useState(false);

  useEffect(() => {
    void chat.start();
  }, []);

  const opened = state.opened;
  const current = state.sessions.find((s) => s.id === opened?.id);
  const userValid = USER_ID.test(userDraft);

  const remove = (session: SessionInfo) => {
    if (window.confirm(`删除会话「${session.title || "未命名"}」？`)) void chat.remove(session.id);
  };

  const removeMcp = (name: string) => {
    if (window.confirm(`删除 MCP 服务「${name}」？它的授权也会一起删除。`)) void chat.removeMcp(name);
  };

  return (
    <div className="app">
      <aside className="side">
        <h1>lgagent playground</h1>
        <form
          className="row user"
          onSubmit={(e) => {
            e.preventDefault();
            if (userValid && userDraft !== state.user) void chat.setUser(userDraft);
          }}
        >
          <label>
            用户
            <input value={userDraft} onChange={(e) => setUserDraft(e.target.value)} aria-invalid={!userValid} aria-label="用户 id" />
          </label>
          <button type="submit" disabled={!userValid || userDraft === state.user}>
            切换
          </button>
        </form>
        <button type="button" className="primary wide" onClick={() => void chat.newSession()}>
          新建会话
        </button>
        <SessionList
          sessions={state.sessions}
          current={opened?.id ?? null}
          hasMore={state.nextCursor !== null}
          live={running ? (opened?.id ?? null) : null}
          onOpen={(id) => id !== opened?.id && void chat.open(id)}
          onDelete={remove}
          onMore={() => void chat.moreSessions()}
        />
        <h2>MCP</h2>
        <McpPanel
          servers={state.mcp}
          authorizing={state.authorizing}
          onAuthorize={authorizeInWindow}
          onComplete={(name, url) => void chat.completeAuth(name, url)}
          onCancel={(name) => void chat.cancelAuth(name)}
          onAdd={(server) => chat.addMcp(server)}
          onRemove={removeMcp}
        />
        <h2>知识库</h2>
        <KnowledgePanel key={state.user} api={api} />
      </aside>
      <main>
        {opened ? (
          <Conversation
            key={opened.key}
            session={opened}
            title={current?.title || "新会话"}
            link={link}
            host={host}
            voice={voice}
            onStop={() => api.interrupt(opened.id).catch((err) => chat.fail(err))}
            onRunning={setRunning}
            onRunEnded={() => void chat.runEnded()}
            loadInterrupted={async () => (await api.history(opened.id)).interrupted}
            onCompact={async () => {
              await api.compact(opened.id);
              return api.history(opened.id);
            }}
            onAuthorize={authorizeInWindow}
          />
        ) : (
          <p className="muted empty">正在加载…</p>
        )}
        {state.error && (
          <p role="alert" className="banner">
            {state.error} <button type="button" onClick={() => chat.dismissError()}>关闭</button>
          </p>
        )}
      </main>
    </div>
  );
}
