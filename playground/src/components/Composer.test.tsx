// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { MAX_SECONDS, type Clip, type Voice } from "../core/voice.ts";
import { Composer } from "./Composer.tsx";

afterEach(cleanup);

const base = { running: false, onSend: async () => true, onStop: () => {}, onCompact: () => {}, canCompact: false, compacting: false };
const shortcuts = [
  { id: "mapping.generate", label: "生成映射" },
  { id: "mapping.revise", label: "修改当前映射" },
];
const ruled = [
  { id: "x.none", label: "无要求", needsPrompt: false },
  { id: "x.must", label: "必填", needsPrompt: true },
];
const box = () => screen.getByLabelText("消息") as HTMLTextAreaElement;
const pressed = (name: string) => (screen.getByRole("button", { name }) as HTMLButtonElement).getAttribute("aria-pressed");
const sendButton = () => screen.getByRole("button", { name: "发送" }) as HTMLButtonElement;
const type = (text: string) => fireEvent.change(screen.getByLabelText("消息"), { target: { value: text } });

it("selects a shortcut on one click and drops it on the next, one at a time", () => {
  render(<Composer {...base} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  expect(pressed("生成映射")).toBe("true");
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  expect([pressed("生成映射"), pressed("修改当前映射")]).toEqual(["false", "true"]);
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  expect(pressed("修改当前映射")).toBe("false");
});

it("sends the selected shortcut together with what was typed, and lets the shortcut go afterwards", async () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "修改当前映射" }));
  type("把 clientId 也映射上");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("把 clientId 也映射上", [], "mapping.revise");
  await waitFor(() => expect(pressed("修改当前映射")).toBe("false"));
});

it("can send a selected shortcut with nothing typed, and cannot send nothing at all", () => {
  render(<Composer {...base} shortcuts={shortcuts} />);
  expect(sendButton().disabled).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  expect(sendButton().disabled).toBe(false);
});

it("keeps the shortcut and the text when the message was not taken", async () => {
  const onSend = vi.fn().mockResolvedValue(false);
  render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  type("先试试");
  fireEvent.click(sendButton());
  await waitFor(() => expect((screen.getByLabelText("消息") as HTMLTextAreaElement).value).toBe("先试试"));
  expect(pressed("生成映射")).toBe("true");
});

it("sends without a shortcut when none is selected, and ignores one that is no longer offered", () => {
  const onSend = vi.fn().mockResolvedValue(true);
  const { rerender } = render(<Composer {...base} onSend={onSend} shortcuts={shortcuts} />);
  fireEvent.click(screen.getByRole("button", { name: "生成映射" }));
  rerender(<Composer {...base} onSend={onSend} shortcuts={[]} />);
  type("hello");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("hello", [], undefined);
});

it("does not let a shortcut be picked while a Run is going, and shows no row when there are none", () => {
  const { container, rerender } = render(<Composer {...base} running shortcuts={shortcuts} />);
  expect((screen.getByRole("button", { name: "生成映射" }) as HTMLButtonElement).disabled).toBe(true);
  rerender(<Composer {...base} />);
  expect(container.querySelector(".shortcuts")).toBeNull();
});

it("does not let a request be written for a shortcut that takes none, and keeps what was already written", async () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={ruled} />);
  type("草稿");
  fireEvent.click(screen.getByRole("button", { name: "无要求" }));
  expect(box().disabled).toBe(true);
  expect(box().value).toBe("草稿");
  fireEvent.click(sendButton());
  expect(onSend).toHaveBeenCalledWith("", [], "x.none");
  await waitFor(() => expect(box().disabled).toBe(false));
  expect(box().value).toBe("草稿");
});

it("cannot send a shortcut that needs a request until one is written", () => {
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} shortcuts={ruled} />);
  fireEvent.click(screen.getByRole("button", { name: "必填" }));
  expect(sendButton().disabled).toBe(true);
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  type("   ");
  expect(sendButton().disabled).toBe(true);
  type("改一下");
  expect(sendButton().disabled).toBe(false);
});

it("leaves the written text alone when a no-request shortcut was not taken, and puts it back for the others", async () => {
  const onSend = vi.fn().mockResolvedValue(false);
  render(<Composer {...base} onSend={onSend} shortcuts={ruled} />);
  type("草稿");
  fireEvent.click(screen.getByRole("button", { name: "无要求" }));
  fireEvent.click(sendButton());
  await waitFor(() => expect(onSend).toHaveBeenCalled());
  expect(box().value).toBe("草稿");
  fireEvent.click(screen.getByRole("button", { name: "无要求" }));
  fireEvent.click(screen.getByRole("button", { name: "必填" }));
  type("改一下");
  fireEvent.click(sendButton());
  await waitFor(() => expect(box().value).toBe("改一下"));
});

const clip = (over: Partial<Clip> = {}): Clip => ({ wav: new Blob(["RIFF"], { type: "audio/wav" }), seconds: 2, peak: 0.3, ...over });
function fakeVoice({ heard = clip(), said = "你好" }: { heard?: Clip; said?: string | Promise<string> } = {}) {
  const recording = { stop: vi.fn(async () => heard), cancel: vi.fn() };
  const voice: Voice = { start: vi.fn(async () => recording), transcribe: vi.fn(async () => said) };
  return { voice, recording };
}
const mic = (name = "语音输入") => screen.getByRole("button", { name }) as HTMLButtonElement;
const speak = async () => {
  fireEvent.click(mic());
  fireEvent.click(await screen.findByRole("button", { name: "停止录音" }));
};

it("shows no microphone when the page cannot record", () => {
  render(<Composer {...base} />);
  expect(screen.queryByRole("button", { name: "语音输入" })).toBeNull();
});

it("records on one click, and on the next writes what was said at the end of the text", async () => {
  const { voice } = fakeVoice({ said: "再看看日志" });
  render(<Composer {...base} voice={voice} />);
  type("帮我查一下");
  await speak();
  await waitFor(() => expect(box().value).toBe("帮我查一下 再看看日志"));
  expect(voice.transcribe).toHaveBeenCalledWith(expect.any(Blob));
  expect(mic().disabled).toBe(false);
});

it("does not add a space after text that already ends in one, nor before the first words", async () => {
  const { voice } = fakeVoice({ said: "好" });
  render(<Composer {...base} voice={voice} />);
  await speak();
  await waitFor(() => expect(box().value).toBe("好"));
  type("看看\n");
  await speak();
  await waitFor(() => expect(box().value).toBe("看看\n好"));
});

it("does not send a recording that has no sound, and says so", async () => {
  const { voice } = fakeVoice({ heard: clip({ peak: 0.001 }) });
  render(<Composer {...base} voice={voice} />);
  await speak();
  expect((await screen.findByRole("alert")).textContent).toBe("没听到声音，请重试");
  expect(voice.transcribe).not.toHaveBeenCalled();
  expect(box().value).toBe("");
});

it("leaves the text alone and says so when nothing was recognized", async () => {
  const { voice } = fakeVoice({ said: "  " });
  render(<Composer {...base} voice={voice} />);
  type("草稿");
  await speak();
  expect((await screen.findByRole("alert")).textContent).toBe("没识别到内容");
  expect(box().value).toBe("草稿");
});

it("shows the server's words when the transcription fails, and can be used again", async () => {
  const { voice } = fakeVoice();
  voice.transcribe = vi.fn().mockRejectedValue(new Error("could not transcribe the audio"));
  render(<Composer {...base} voice={voice} />);
  await speak();
  expect((await screen.findByRole("alert")).textContent).toBe("could not transcribe the audio");
  await waitFor(() => expect(mic().disabled).toBe(false));
});

it("says the microphone cannot be used when the browser refuses it", async () => {
  const { voice } = fakeVoice();
  voice.start = vi.fn().mockRejectedValue(new Error("denied"));
  render(<Composer {...base} voice={voice} />);
  fireEvent.click(mic());
  expect((await screen.findByRole("alert")).textContent).toBe("无法使用麦克风，请检查浏览器权限");
  expect(mic().disabled).toBe(false);
});

it("cannot be started while a Run is going, while compressing, or for a shortcut that takes no request", () => {
  const { voice } = fakeVoice();
  const { rerender } = render(<Composer {...base} voice={voice} running />);
  expect(mic().disabled).toBe(true);
  rerender(<Composer {...base} voice={voice} compacting />);
  expect(mic().disabled).toBe(true);
  rerender(<Composer {...base} voice={voice} shortcuts={ruled} />);
  expect(mic().disabled).toBe(false);
  fireEvent.click(screen.getByRole("button", { name: "无要求" }));
  expect(mic().disabled).toBe(true);
});

it("throws the recording away when a Run starts under it", async () => {
  const { voice, recording } = fakeVoice();
  const { rerender } = render(<Composer {...base} voice={voice} />);
  fireEvent.click(mic());
  await screen.findByRole("button", { name: "停止录音" });
  rerender(<Composer {...base} voice={voice} running />);
  expect(recording.cancel).toHaveBeenCalledTimes(1);
  expect(mic().disabled).toBe(true);
  expect(voice.transcribe).not.toHaveBeenCalled();
});

it("cannot send while a recording is being turned into text, and can afterwards", async () => {
  let done!: (text: string) => void;
  const { voice } = fakeVoice({ said: new Promise<string>((resolve) => (done = resolve)) });
  const onSend = vi.fn().mockResolvedValue(true);
  render(<Composer {...base} onSend={onSend} voice={voice} />);
  type("先写一句");
  await speak();
  await waitFor(() => expect(mic("转写中").disabled).toBe(true));
  expect(sendButton().disabled).toBe(true);
  fireEvent.keyDown(box(), { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  await act(async () => done("再补一句"));
  await waitFor(() => expect(box().value).toBe("先写一句 再补一句"));
  expect(sendButton().disabled).toBe(false);
});

it("drops a transcription that comes back after the recording was given up", async () => {
  let done!: (text: string) => void;
  const { voice } = fakeVoice({ said: new Promise<string>((resolve) => (done = resolve)) });
  const { rerender } = render(<Composer {...base} voice={voice} />);
  await speak();
  await waitFor(() => expect(voice.transcribe).toHaveBeenCalled());
  rerender(<Composer {...base} voice={voice} running />);
  await act(async () => done("晚到的话"));
  expect(box().value).toBe("");
});

it("stops by itself after the longest recording", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  try {
    const { voice, recording } = fakeVoice();
    render(<Composer {...base} voice={voice} />);
    fireEvent.click(mic());
    await act(async () => {});
    expect(recording.stop).not.toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(MAX_SECONDS * 1000);
    });
    expect(recording.stop).toHaveBeenCalledTimes(1);
  } finally {
    vi.useRealTimers();
  }
});
