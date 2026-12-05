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
