import os

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI
from llama_index.embeddings.openai import OpenAIEmbedding


class ReasoningChatOpenAI(ChatOpenAI):
    """`ChatOpenAI` drops the `reasoning_content` that OpenAI-compatible services stream beside the answer; this keeps it in `additional_kwargs`."""

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        generation = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        choices = chunk.get("choices") or []
        reasoning = (choices[0].get("delta") or {}).get("reasoning_content") if choices else None
        if generation is not None and reasoning:
            generation.message.additional_kwargs["reasoning_content"] = reasoning
        return generation


def _make_bedrock(name: str | None) -> BaseChatModel:
    from botocore.config import Config  # imported here so the OpenAI path does not load boto3
    from langchain_aws import ChatBedrockConverse

    if not name:
        raise SystemExit("LG_MODEL must name a Bedrock model or inference profile when LG_PROVIDER=bedrock")
    return ChatBedrockConverse(
        model=name,  # region and credentials come from the standard AWS environment variables / credential chain
        streaming=True,
        timeout=int(float(os.environ.get("LG_MODEL_TIMEOUT", "60"))),
        max_retries=2,
        reasoning_effort=os.environ.get("LG_REASONING_EFFORT") or None,
        # shortcut: 50 connections for concurrent streams (botocore's default is 10); size it from real traffic.
        config=Config(max_pool_connections=50),
    )


def make_model(name: str | None = None) -> BaseChatModel:
    if os.environ.get("LG_PROVIDER", "openai") == "bedrock":
        return _make_bedrock(name or os.environ.get("LG_MODEL"))
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return ReasoningChatOpenAI(
        model=name or os.environ.get("LG_MODEL", "deepseek-v4.1-flash-1017"),
        base_url=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        streaming=True,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )


def make_guard_model() -> BaseChatModel | None:
    """The model for the topic check when `LG_GUARD_MODEL` names one; None leaves the check to the main model."""
    name = os.environ.get("LG_GUARD_MODEL")
    return make_model(name) if name else None


def make_embed_model() -> OpenAIEmbedding | None:
    """The embedding model for the knowledge base when `LG_EMBED_MODEL` names one, called through the same service as the chat model; None means there is no knowledge base."""
    name = os.environ.get("LG_EMBED_MODEL")
    if not name:
        return None
    api_key = os.environ.get("DMXAPI_API_KEY")
    if not api_key:
        raise SystemExit("DMXAPI_API_KEY is not set")
    return OpenAIEmbedding(
        model_name=name,
        api_base=os.environ.get("LG_BASE_URL", "https://www.dmxapi.cn/v1"),
        api_key=api_key,
        timeout=float(os.environ.get("LG_MODEL_TIMEOUT", "60")),
        max_retries=2,
    )
