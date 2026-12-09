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
