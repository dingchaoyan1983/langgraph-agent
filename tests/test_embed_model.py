import pytest
from llama_index.embeddings.openai import OpenAIEmbedding

from lgagent.models import make_embed_model


def test_no_embedding_model_means_no_knowledge_base(monkeypatch):
    monkeypatch.delenv("LG_EMBED_MODEL", raising=False)
    assert make_embed_model() is None


def test_a_named_model_needs_the_key(monkeypatch):
    monkeypatch.setenv("LG_EMBED_MODEL", "some-embedding")
    monkeypatch.delenv("DMXAPI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="DMXAPI_API_KEY"):
        make_embed_model()


def test_the_model_is_called_through_the_chat_models_service(monkeypatch):
    monkeypatch.setenv("LG_EMBED_MODEL", "qwen3.7-text-embedding")
    monkeypatch.setenv("DMXAPI_API_KEY", "key")
    monkeypatch.setenv("LG_BASE_URL", "https://models.example/v1")
    model = make_embed_model()
    assert isinstance(model, OpenAIEmbedding)
    assert (model.model_name, model.api_base) == ("qwen3.7-text-embedding", "https://models.example/v1")
