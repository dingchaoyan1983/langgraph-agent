import { useSyncExternalStore } from "react";
import { Api } from "./core/api.ts";
import { Chat } from "./core/chat.ts";
import { canRecord, startRecording } from "./core/recorder.ts";
import { chatLink } from "./core/transport.ts";
import type { Voice } from "./core/voice.ts";

const USER_KEY = "lgagent.playground.user";

export const USER_ID = /^[A-Za-z0-9_-]{1,64}$/;

const saved = localStorage.getItem(USER_KEY);
let user = saved !== null && USER_ID.test(saved) ? saved : "alice";

/** The engine trusts whoever the request says it is; the page lets you say it, to see how users are kept apart. */
export const api = new Api(() => user);
export const chat = new Chat(api, {
  user,
  onUser: (next) => {
    user = next;
    localStorage.setItem(USER_KEY, next);
  },
});

export const link = chatLink(api);

/** Only a browser that can record gets a microphone in the chat. */
export const voice: Voice | undefined = canRecord() ? { start: startRecording, transcribe: (wav) => api.transcribe(wav) } : undefined;

export const useChatState = () => useSyncExternalStore(chat.subscribe, chat.getState);
