"""
What the model is told about what the CV does not show.

A candidate who follows advice must not end up claiming what they cannot do.
"""

import pytest

from app.agents.agent_chat import build_system_prompt
from app.agents.nodes.recommender import _build_recommender_system_prompt


def _words(prompt: str) -> str:
    return " ".join(prompt.split())


@pytest.mark.parametrize("detail", ["concise", "detailed"])
def test_a_recommendation_adds_a_skill_only_if_it_was_practised(detail):
    prompt = _words(_build_recommender_system_prompt("fr", detail))

    assert "only if they have really practised it" in prompt
    assert "never to add it anyway" in prompt
    assert "mere exposure is not practice" in prompt
    assert "Never invent a figure or a result" in prompt


def test_the_chat_asks_before_writing_a_line():
    state = {
        "language": "fr", "score": "60", "recommendations": "", "job_description": "Kubernetes",
        "cv": "Docker", "messages": [],
    }

    prompt = _words(build_system_prompt(state))

    assert "first ask whether they have practised it" in prompt
    assert "Until they answer, write no blockquote about it" in prompt
    assert "Never advise adding it anyway" in prompt
    assert "Do not end it with a benefit they did not state" in prompt
    assert "Never invent a figure or a result" in prompt
