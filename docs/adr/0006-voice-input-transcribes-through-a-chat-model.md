# 语音输入用对话模型转写（`/chat/completions` + `input_audio`），不走 `/audio/transcriptions`

> 后续决定：`LG_PROVIDER=bedrock` 时，语音输入改默认用 Amazon Transcribe 的同步 API（`LG_STT_PROVIDER=transcribe`），因为 Bedrock 上能收音频的对话模型只有 Voxtral（试用效果不好），Nova Sonic 又不支持中文；对话模型转写仍保留，`LG_PROVIDER=openai` 时的行为不变。见 `docs/research/amazon-transcribe-voice-input.md`。本文保持当时的原貌。

语音输入需要把一段短录音转成文字。后端新增 `POST /transcribe`，由一个可换的转写函数（`stt.make_transcriber`）调用 `qwen3.8-omni-flash`：它是全模态对话模型，没有专用转写接口，所以走 `{LG_BASE_URL}/chat/completions`，音频放进 `input_audio` 内容块，再配一句只许逐字转写的提示词。模型名由 `LG_STT_MODEL` 配置。前端只负责录音和回填输入框，音频不进附件通道（见 `CONTEXT.md` 的“语音输入”）。

## Considered Options

- **`/audio/transcriptions`（Whisper 一类专用转写接口）**：接口形状标准、模型只会转写；但要求的模型换成了 `qwen3.8-omni-flash`，网关上它不在这个接口里。
- **音频当附件直接发给主模型（方案 C）**：要改附件定义、校验、存储、压缩和话题检查，且每次读到这条消息都要重新处理音频。
- **用对话模型转写（采用）**：不碰附件链路，换服务商只换转写函数。

## Consequences

- 它是对话模型，提示词不严就会“回答”音频里的问题而不是转写（2026-12-17 实测：同一段音频，提示词换成“请回答说话人的问题”，返回了一大段建议）。转写提示词必须写死、只许输出文字；用户说的话不能拼进提示词。
- 静音或纯噪声会被“转写”成一句话（实测 2 秒静音返回 `呃，就是那个什么。`）。所以前端在上传前要先判断是否有声音，不能指望模型返回空。
- 默认开启深度思考且思考 token 计费，转写请求必须带 `reasoning_effort: "none"`（实测网关接受，思考内容为空，约快一半）。
- 官方只列了 AMR、WAV、3GP、3GPP、AAC、MP3 为支持的音频格式，浏览器 `MediaRecorder` 默认的 webm/opus 不在其中，所以前端把录音转成 16 kHz 单声道 WAV 再上传（60 秒约 1.9 MB，Base64 后需小于 10 MB 的限制之内）。
- 音频和转写全文不写入日志，音频不落盘。
