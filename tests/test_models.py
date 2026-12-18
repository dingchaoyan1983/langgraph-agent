import pytest
from langchain_core.messages import AIMessageChunk

from lgagent.models import make_guard_model, make_model


def test_make_model_sets_a_request_timeout_and_a_retry_cap(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    model = make_model()
    assert model.request_timeout == 60
    assert model.max_retries == 2


def test_the_guard_model_is_the_main_one_unless_the_environment_names_another(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    monkeypatch.delenv("LG_GUARD_MODEL", raising=False)
    assert make_guard_model() is None
    monkeypatch.setenv("LG_GUARD_MODEL", "small-model")
    guard = make_guard_model()
    assert guard.model_name == "small-model" and guard.request_timeout == 60 and guard.max_retries == 2

def streamed(delta):
    return make_model()._convert_chunk_to_generation_chunk({"choices": [{"delta": delta}]}, AIMessageChunk, None)

def test_the_reasoning_a_service_streams_beside_the_answer_is_kept(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    chunk = streamed({"role": "assistant", "content": "", "reasoning_content": "We"})
    assert chunk.message.additional_kwargs["reasoning_content"] == "We"

def test_a_delta_without_reasoning_adds_none(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    assert "reasoning_content" not in streamed({"role": "assistant", "content": "hi"}).message.additional_kwargs

def test_the_reasoning_of_the_chunks_adds_up_to_the_whole_of_it(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    whole = streamed({"content": "", "reasoning_content": "We "}).message + streamed({"content": "", "reasoning_content": "need"}).message
    assert whole.additional_kwargs["reasoning_content"] == "We need"


def test_bedrock_provider_builds_a_converse_model_with_the_same_timeout_and_retry_cap(monkeypatch):
    monkeypatch.setenv("LG_PROVIDER", "bedrock")
    monkeypatch.setenv("LG_MODEL", "us.test.model")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "k")
    model = make_model()
    assert type(model).__name__ == "ChatBedrockConverse"
    assert model.client.meta.config.read_timeout == 60
    assert model.client.meta.config.retries["total_max_attempts"] == 3
    monkeypatch.setenv("LG_GUARD_MODEL", "us.test.small")
    assert type(make_guard_model()).__name__ == "ChatBedrockConverse"


def test_bedrock_provider_needs_a_model_name(monkeypatch):
    monkeypatch.setenv("LG_PROVIDER", "bedrock")
    monkeypatch.delenv("LG_MODEL", raising=False)
    with pytest.raises(SystemExit):
        make_model()
