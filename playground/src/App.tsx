import { useEffect, useRef, useState } from "react";
import { Composer } from "./components/Composer.tsx";
import { McpPanel } from "./components/McpPanel.tsx";
import { SessionList } from "./components/SessionList.tsx";
import { Transcript } from "./components/Transcript.tsx";
import type { SessionInfo } from "./core/types.ts";
import { chat, USER_ID, useChatState } from "./useChat.ts";

const NEAR_BOTTOM_PX = 60;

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
  const [userDraft, setUserDraft] = useState(state.user);
  const transcript = useRef<HTMLElement>(null);
  const following = useRef(true);

  useEffect(() => {
    void chat.start();
  }, []);

  useEffect(() => {
    const el = transcript.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [state.turns]);

  const current = state.sessions.find((s) => s.id === state.sessionId);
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
          current={state.sessionId}
          hasMore={state.nextCursor !== null}
          live={state.running ? state.sessionId : null}
          onOpen={(id) => id !== state.sessionId && void chat.open(id)}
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
      </aside>
      <main>
        <header>
          <h2>{current?.title || (state.sessionId ? "新会话" : "")}</h2>
          <span className="grow" />
          {state.resumable && !state.running && (
            <span className="notice">
              上一次的 Run 被打断了。
              <button type="button" onClick={() => void chat.resume()}>
                继续
              </button>
              <small className="muted">（直接发新消息会放弃它）</small>
            </span>
          )}
        </header>
        <section
          className="transcript"
          ref={transcript}
          onScroll={(e) => {
            const el = e.currentTarget;
            following.current = el.scrollHeight - el.scrollTop - el.clientHeight < NEAR_BOTTOM_PX;
          }}
        >
          {state.sessionId ? (
            <Transcript
              turns={state.turns}
              running={state.running}
              actions={{
                sessionId: state.sessionId,
                busy: state.running,
                onReply: (callId, answer) => void chat.replyForm(callId, answer),
                onCancel: (callId) => void chat.cancelForm(callId),
                onAuthorize: authorizeInWindow,
              }}
            />
          ) : (
            <p className="muted empty">还没有打开的会话。发一条消息，或者新建一个。</p>
          )}
        </section>
        {state.error && (
          <p role="alert" className="banner">
            {state.error} <button type="button" onClick={() => chat.dismissError()}>关闭</button>
          </p>
        )}
        <Composer
          running={state.running}
          onSend={(text, files) => {
            following.current = true;
            return chat.send(text, files);
          }}
          onStop={() => void chat.interrupt()}
        />
      </main>
    </div>
  );
}
