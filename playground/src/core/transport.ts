import { DefaultChatTransport, type UIMessage } from "ai";
import { HttpError, errorText, type Api } from "./api.ts";

type Answered = { toolCallId: string; state: "output-available" | "output-error"; output?: unknown; errorText?: string };

const answered = (part: any): part is Answered => part.type === "tool-AskForm" && (part.state === "output-available" || part.state === "output-error");

/** The answer the user has just given to a question, or the cancelling of it: it is the last thing in the reply, with nothing after it yet. */
export function answeredForm(messages: UIMessage[]): Answered | undefined {
  const last = messages.at(-1);
  const part = last?.role === "assistant" ? last.parts.at(-1) : undefined;
  return part && answered(part) ? part : undefined;
}

/**
 * The chat's way to the engine. `transport` sends each request to the endpoint that suits what the last message says: a question answered, a Run to resume, or a message.
 * An answer is sent once: a Run that ends with nothing after it leaves the answer last in the reply, and sending again for that would never end.
 */
export function chatLink(api: Api) {
  const sent = new Set<string>();
  const headers = () => ({ "X-User-Id": api.currentUser() });

  const transport = new DefaultChatTransport<UIMessage>({
    api: "/sessions",
    headers,
    fetch: (async (input: RequestInfo | URL, init?: RequestInit) => {
      const response = await api.fetch(input, init);
      if (!response.ok) throw new HttpError(response.status, await errorText(response));
      return response;
    }) as typeof fetch,
    prepareSendMessagesRequest: ({ id, messages, body }) => {
      const session = `/sessions/${encodeURIComponent(id)}`;
      const answer = answeredForm(messages);
      if (body?.action === "resume") return { api: `${session}/resume`, body: {} };
      if (answer) sent.add(answer.toolCallId);
      if (answer?.state === "output-error") return { api: `${session}/form/cancel`, body: { message: answer.errorText || undefined } };
      if (answer) return { api: `${session}/form/reply`, body: { answer: answer.output } };
      return { api: `${session}/messages`, body: { messages: messages.slice(-1) } };
    },
    prepareReconnectToStreamRequest: ({ id }) => ({ api: `/sessions/${encodeURIComponent(id)}/events` }),
  });

  /** When the chat sends by itself. The built-in `lastAssistantMessageIsCompleteWithToolCalls` would also send after a Run that merely ended on a tool result. */
  const shouldSend = ({ messages }: { messages: UIMessage[] }): boolean => {
    const answer = answeredForm(messages);
    return answer !== undefined && !sent.has(answer.toolCallId);
  };

  /** The question as it was before the answer, for an answer the engine refused. The same list when there is no answer to take back. */
  const reopenAnswer = (messages: UIMessage[]): UIMessage[] => {
    const last = messages.at(-1);
    const answer = answeredForm(messages);
    if (!answer || !last) return messages;
    sent.delete(answer.toolCallId);
    const { output: _output, errorText: _error, ...asked } = last.parts.at(-1) as any;
    return [...messages.slice(0, -1), { ...last, parts: [...last.parts.slice(0, -1), { ...asked, state: "input-available" }] }];
  };

  return { transport, shouldSend, reopenAnswer };
}
