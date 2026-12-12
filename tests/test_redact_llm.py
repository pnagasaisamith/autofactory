"""Secret redaction and the (fake-client only) LLM adapter."""

import json
from types import SimpleNamespace

import pytest

from autofactory.agents import BlockedError
from autofactory.agents.llm import AnthropicProvider, structured
from autofactory.models import RequirementsSpec
from autofactory.redact import redact, redact_text


@pytest.mark.parametrize(
    "secret",
    [
        "sk-ant-api03-abcdefghijklmnop",
        "ghp_abcdefghijklmnopqrstuvwxyz0123",
        "AKIAABCDEFGHIJKLMNOP",
        "Bearer abcdefghijklmnopqrstuvwxyz",
        "api_key = abcdef123456",
    ],
)
def test_redacts_known_secret_shapes(secret):
    text, n = redact_text(f"before {secret} after")
    assert n >= 1 and secret.split()[-1] not in text


def test_redact_leaves_normal_text_and_names_alone():
    text = "Needs WHATSAPP_ACCESS_TOKEN from the Meta app; keep tokens in env vars"
    assert redact_text(text) == (text, 0)
    assert redact({"a": ["ok", "token: abcdef123456"]})["a"][1] == "token: [REDACTED]"


class FakeClient:
    def __init__(self, replies):
        self.replies, self.calls = list(replies), 0
        self.messages = SimpleNamespace(create=self.create)

    def create(self, **kw):
        self.calls += 1
        text = self.replies.pop(0)
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=text)], usage=SimpleNamespace(input_tokens=100, output_tokens=50))


VALID = {
    "summary": "s", "confirmed_requirements": ["[owner:idea] x"], "assumptions": [], "missing_requirements": [], "integrations": [],
    "feasibility": {"verdict": "feasible", "reasons": []}, "operating_costs": [], "security_privacy": [], "required_credentials": [],
    "complexity": "low", "smallest_useful_v1": "v1",
}


def make_provider(settings, replies):
    s = type(settings).from_env(home=settings.home, llm_provider="anthropic", anthropic_api_key="k" * 10, anthropic_model="m",
                                price_in_per_mtok=1.0, price_out_per_mtok=2.0)
    return AnthropicProvider(s, client=FakeClient(replies))


def test_provider_refuses_without_key_model_or_prices(settings):
    with pytest.raises(BlockedError):
        AnthropicProvider(settings)
    with pytest.raises(BlockedError):
        AnthropicProvider(type(settings).from_env(home=settings.home, anthropic_api_key="k" * 10, anthropic_model="m"))


def test_structured_output_validates_and_tracks_cost(settings):
    p = make_provider(settings, ["```json\n" + json.dumps(VALID) + "\n```"])
    res = structured(p, "sys", "idea", RequirementsSpec)
    assert res.output.generated_by.method == "llm"  # provenance is stamped by the host, not trusted from the model
    assert res.usage.tokens_in == 100 and res.usage.usd == pytest.approx(100 / 1e6 * 1 + 50 / 1e6 * 2)


def test_structured_output_repairs_once_then_gives_up_boundedly(settings):
    p = make_provider(settings, ["not json", json.dumps(VALID)])
    assert structured(p, "sys", "idea", RequirementsSpec).output.complexity == "low"
    assert p.client.calls == 2
    p2 = make_provider(settings, ["bad", "bad", "bad", "bad"])
    with pytest.raises(ValueError):
        structured(p2, "sys", "idea", RequirementsSpec)
    assert p2.client.calls == 3  # initial + 2 repairs, no infinite loop
