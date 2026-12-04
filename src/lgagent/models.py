import os

from langchain_openai import ChatOpenAI


def make_model() -> ChatOpenAI:
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return ChatOpenAI(
        model=os.environ.get("LG_MODEL", "deepseek-v4.1-flash-1017"),
        base_url=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        streaming=True,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )
