import io
import json
from unittest.mock import MagicMock

import pytest
from langchain_aws import BedrockEmbeddings
from llama_index.embeddings.openai import OpenAIEmbedding

from lgagent.models import BedrockEmbedding, make_embed_model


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


def fake_bedrock(model_id):
    """A `BedrockEmbedding` over a client that records each request body and answers `[len(text), 1.0]` for every text."""
    requests = []

    def invoke_model(body, modelId, accept, contentType):
        request = json.loads(body)
        requests.append(request)
        if "texts" in request:  # Cohere takes a list of texts
            reply = {"embeddings": [[float(len(text)), 1.0] for text in request["texts"]]}
        else:  # Titan takes one text
            reply = {"embedding": [float(len(request["inputText"])), 1.0]}
        return {"body": io.BytesIO(json.dumps(reply).encode())}

    client = MagicMock()
    client.invoke_model.side_effect = invoke_model
    return BedrockEmbedding(BedrockEmbeddings(model_id=model_id, client=client, region_name="us-east-1"), model_id), requests


async def test_a_titan_batch_is_one_request_per_text_and_comes_back_in_order():
    model, requests = fake_bedrock("amazon.titan-embed-text-v2:0")
    assert await model.aget_text_embedding_batch(["ab", "cde", "f"]) == [[2.0, 1.0], [3.0, 1.0], [1.0, 1.0]]
    assert sorted(request["inputText"] for request in requests) == ["ab", "cde", "f"]
    assert await model.aget_query_embedding("hello") == [5.0, 1.0]


def test_bedrock_provider_builds_a_bedrock_embedding_without_the_openai_key_and_with_the_chat_models_timeout_and_retry_cap(monkeypatch):
    monkeypatch.setenv("LG_PROVIDER", "bedrock")
    monkeypatch.setenv("LG_EMBED_MODEL", "amazon.titan-embed-text-v2:0")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_BEARER_TOKEN_BEDROCK", "k")
    monkeypatch.delenv("DMXAPI_API_KEY", raising=False)
    model = make_embed_model()
    assert isinstance(model, BedrockEmbedding) and model.model_name == "amazon.titan-embed-text-v2:0"
    config = model._embeddings.client.meta.config
    assert config.read_timeout == 60
    assert config.retries["total_max_attempts"] == 3


def test_bedrock_provider_without_an_embedding_model_means_no_knowledge_base(monkeypatch):
    monkeypatch.setenv("LG_PROVIDER", "bedrock")
    monkeypatch.delenv("LG_EMBED_MODEL", raising=False)
    assert make_embed_model() is None


async def test_a_cohere_batch_is_one_request_and_a_query_is_sent_as_a_search_query():
    model, requests = fake_bedrock("cohere.embed-multilingual-v3")
    assert await model.aget_text_embedding_batch(["ab", "cde"]) == [[2.0, 1.0], [3.0, 1.0]]
    assert await model.aget_query_embedding("hello") == [5.0, 1.0]
    assert [(request["input_type"], request["texts"]) for request in requests] == [("search_document", ["ab", "cde"]), ("search_query", ["hello"])]


def test_the_blocking_calls_reach_the_same_model():
    model, requests = fake_bedrock("amazon.titan-embed-text-v2:0")
    assert model.get_text_embedding("ab") == [2.0, 1.0]
    assert model.get_query_embedding("hello") == [5.0, 1.0]
    assert model.get_text_embedding_batch(["ab", "cde"]) == [[2.0, 1.0], [3.0, 1.0]]
    assert len(requests) == 4
