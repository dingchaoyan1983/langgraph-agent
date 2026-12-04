from lgagent.models import make_model


def test_make_model_sets_a_request_timeout_and_a_retry_cap(monkeypatch):
    monkeypatch.setenv("DMXAPI_API_KEY", "k")
    model = make_model()
    assert model.request_timeout == 60
    assert model.max_retries == 2
