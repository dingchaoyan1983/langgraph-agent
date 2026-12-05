import os

from langchain_openai import ChatOpenAI


def make_model(name: str | None = None) -> ChatOpenAI:
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return ChatOpenAI(
        model=name or os.environ.get("LG_MODEL", "deepseek-v4.1-flash-1017"),
        base_url=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        streaming=True,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )


def make_guard_model() -> ChatOpenAI | None:
    """The model for the topic check when `LG_GUARD_MODEL` names one; None leaves the check to the main model."""
    name = os.environ.get("LG_GUARD_MODEL")
    return make_model(name) if name else None
