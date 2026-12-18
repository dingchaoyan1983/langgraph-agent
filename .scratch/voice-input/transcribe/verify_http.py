"""Posts the two sample recordings to a running `lgagent serve` and checks what comes back.

    uv run --no-sync python .scratch/voice-input/transcribe/verify_http.py <port> <directory with sample1.wav and sample2.wav>
"""

import sys
from pathlib import Path

import httpx

EXPECTED = {
    "sample1.wav": "今天下午3点开会，请帮我查一下上个月的销售报表，一共是1,234元。",
    "sample2.wav": "请用 Python 写一个函数，把知识库里的文档上传到服务器。",
}

port, folder = sys.argv[1], Path(sys.argv[2])
failed = False
for name, want in EXPECTED.items():
    reply = httpx.post(
        f"http://127.0.0.1:{port}/transcribe",
        content=(folder / name).read_bytes(),
        headers={"X-User-Id": "verify", "Content-Type": "audio/wav"},
        timeout=60,
    )
    text = reply.json().get("text") if reply.status_code == 200 else None
    print(name, reply.status_code, "MATCH" if text == want else "DIFF", ascii(text))
    failed |= text != want
raise SystemExit(1 if failed else 0)
