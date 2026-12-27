"""The analysis calls the server the user set, as the chat does."""

import pytest

from app.agents.nodes import recommender, scorer


class Stop(Exception):
    pass


@pytest.mark.parametrize("module, node", [
    (scorer, "compute_score_node"),
    (recommender, "generate_recommendations_node"),
])
async def test_the_saved_address_reaches_the_model(monkeypatch, module, node):
    calls: list[dict] = []

    def get_llm(**kwargs):
        calls.append(kwargs)
        raise Stop

    monkeypatch.setattr(module.ProviderService, "get_llm", staticmethod(get_llm))
    state = {
        "analyse_id": "a", "provider": "custom", "model": "m", "api_key": "",
        "base_url": "https://llm.example.com/v1", "cv_text": "", "job_text": "",
    }
    try:
        await getattr(module, node)(state)
    except Exception:  # noqa: BLE001 - only the arguments matter here
        pass
    assert calls[0]["base_url"] == "https://llm.example.com/v1"
