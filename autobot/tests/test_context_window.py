"""Context-window lookup for the summarization budget (conversation/summarizer.py).

Runs against a fake litellm map so the result never depends on the network
fetch litellm does at import.
"""

import pytest

from conversation import summarizer as s
from settings import get_settings

# Captured before the autouse fixture swaps it for the fake map.
REAL_LITELLM_MAP = s._litellm_map

FAKE_MAP = {
    # NVIDIA NIM entries: output limit only — must never be used as the window.
    "nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b": {
        "litellm_provider": "nvidia_nim", "mode": "chat", "max_output_tokens": 32768,
    },
    # The same model elsewhere (note NVIDIA's HF casing / "NVIDIA-" prefix).
    "baseten/nvidia/NVIDIA-Nemotron-3-Ultra-550B-A55B": {
        "litellm_provider": "baseten", "mode": "chat", "max_input_tokens": 202800,
    },
    "azure_ai/nemotron-3-ultra-550b-a55b": {
        "litellm_provider": "azure_ai", "mode": "chat", "max_input_tokens": 262144,
    },
    "somehost/nemotron-3-ultra-550b-a55b": {
        "litellm_provider": "somehost", "mode": "chat", "max_input_tokens": 1048576,
    },
    # Exact provider entry.
    "cerebras/gpt-oss-120b": {
        "litellm_provider": "cerebras", "mode": "chat", "max_input_tokens": 131072,
    },
    "groq/llama-3.3-70b-versatile": {
        "litellm_provider": "groq", "mode": "chat", "max_input_tokens": 131072,
    },
    # Bare key owned by a provider.
    "gpt-4o": {"litellm_provider": "openai", "mode": "chat", "max_input_tokens": 128000},
    # Kimi on several hosts with different caps.
    "fireworks_ai/accounts/fireworks/models/kimi-k2-instruct-0905": {
        "litellm_provider": "fireworks_ai", "mode": "chat", "max_input_tokens": 262144,
    },
    "together_ai/moonshotai/Kimi-K2-Instruct-0905": {
        "litellm_provider": "together_ai", "mode": "chat", "max_input_tokens": 262144,
    },
    "deepinfra/moonshotai/Kimi-K2-Instruct-0905": {
        "litellm_provider": "deepinfra", "mode": "chat", "max_input_tokens": 224000,
    },
    # Embedding entries never count.
    "somehost/embed-nemotron": {
        "litellm_provider": "somehost", "mode": "embedding", "max_input_tokens": 8192,
    },
    # Junk values are ignored.
    "badhost/tiny-model": {"litellm_provider": "badhost", "mode": "chat", "max_input_tokens": 10},
}


@pytest.fixture(autouse=True)
def _fake_map(monkeypatch):
    monkeypatch.setattr(s, "_litellm_map", lambda: FAKE_MAP)
    monkeypatch.setattr(get_settings(), "AUTOBOT_MODEL_CONTEXT_WINDOWS", "")
    s._resolve_context_window.cache_clear()
    yield
    s._resolve_context_window.cache_clear()


def test_exact_provider_entry_wins_over_table():
    assert s.get_model_context_window("gpt-oss-120b", "cerebras") == 131072


def test_bare_key_belongs_to_its_provider():
    assert s.get_model_context_window("gpt-4o", "openai") == 128000


def test_nim_output_limit_is_never_the_window():
    # No usable exact entry → other hosts' lower median of 202800/262144/1048576.
    assert s.get_model_context_window(
        "nvidia/nemotron-3-ultra-550b-a55b", "nvidia_nim",
    ) == 262144


def test_openrouter_free_suffix_matches_other_hosts():
    assert s.get_model_context_window(
        "nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter",
    ) == 262144


def test_other_hosts_lower_median_is_conservative(monkeypatch):
    # 224000, 262144, 262144 → the middle value.
    assert s.get_model_context_window(
        "moonshotai/kimi-k2-instruct-0905", "nvidia_nim",
    ) == 262144
    assert s._from_litellm_hosts("x/kimi-k2-instruct-0905") == (262144, 3)
    # Even count → the lower of the two middle values.
    fake = {
        k: {"mode": "chat", "max_input_tokens": v}
        for k, v in {"a/m-1": 100_000, "b/m-1": 200_000}.items()
    }
    monkeypatch.setattr(s, "_litellm_map", lambda: fake)
    assert s._from_litellm_hosts("m-1") == (100_000, 2)


def test_other_hosts_guess_is_capped(monkeypatch):
    # Two 1M hosts (Nemotron 3.5 Super VL on baseten/nebius) → still 262144.
    fake = {
        "baseten/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B":
            {"mode": "chat", "max_input_tokens": 1048576},
        "wandb/nvidia/NVIDIA-Nemotron-3.5-Super-VL-120B-A12B":
            {"mode": "chat", "max_input_tokens": 1049000},
    }
    monkeypatch.setattr(s, "_litellm_map", lambda: fake)
    assert s.get_model_context_window(
        "nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia_nim",
    ) == 262144


def test_override_can_go_above_the_guess_cap(monkeypatch):
    monkeypatch.setattr(
        get_settings(), "AUTOBOT_MODEL_CONTEXT_WINDOWS",
        "nemotron-3.5-super-vl-120b-a12b=1000000",
    )
    assert s.get_model_context_window(
        "nvidia/nemotron-3.5-super-vl-120b-a12b", "nvidia_nim",
    ) == 1_000_000


def test_table_used_when_litellm_has_nothing():
    assert s.get_model_context_window("openai/gpt-oss-20b", "nvidia_nim") == 131072
    assert s.get_model_context_window("meta/llama-3.3-70b-instruct", "nvidia_nim") == 131072
    assert s.get_model_context_window("mistral-small-3.2-24b-instruct", "openrouter") == 128000


def test_default_for_unknown_and_junk():
    assert s.get_model_context_window("nobody/never-heard-of-it", "openrouter") == 32_000
    assert s.get_model_context_window("tiny-model", "badhost") == 32_000
    assert s.get_model_context_window("", "openrouter") == 32_000


def test_embedding_entries_ignored():
    assert s._from_litellm_hosts("embed-nemotron") is None


def test_override_beats_everything(monkeypatch):
    monkeypatch.setattr(
        get_settings(), "AUTOBOT_MODEL_CONTEXT_WINDOWS",
        "nvidia_nim/nvidia/nemotron-3-ultra-550b-a55b=500000, gpt-oss-120b = 64_000",
    )
    s._resolve_context_window.cache_clear()
    # provider/model exact
    assert s.get_model_context_window(
        "nvidia/nemotron-3-ultra-550b-a55b", "nvidia_nim",
    ) == 500000
    # the same model via another provider doesn't take the provider-scoped key
    assert s.get_model_context_window(
        "nvidia/nemotron-3-ultra-550b-a55b:free", "openrouter",
    ) == 262144
    # a bare model key applies on any provider, beating the exact litellm entry
    assert s.get_model_context_window("gpt-oss-120b", "cerebras") == 64_000


def test_bad_override_entries_are_skipped(caplog):
    parsed = s._parse_overrides("ok-model=200000,noequals,bad=abc,small=100,=5000")
    assert parsed == {"ok-model": 200000}
    assert "Bad AUTOBOT_MODEL_CONTEXT_WINDOWS entry" in caplog.text


def test_result_is_cached_per_provider_and_model(monkeypatch):
    calls = []
    monkeypatch.setattr(s, "_litellm_map", lambda: calls.append(1) or FAKE_MAP)
    s._resolve_context_window.cache_clear()
    s.get_model_context_window("gpt-oss-120b", "cerebras")
    first = len(calls)
    s.get_model_context_window("gpt-oss-120b", "cerebras")
    assert len(calls) == first


def test_missing_litellm_map_falls_back_to_table(monkeypatch):
    import litellm

    monkeypatch.setattr(s, "_litellm_map", REAL_LITELLM_MAP)
    monkeypatch.setattr(litellm, "model_cost", None, raising=False)
    s._resolve_context_window.cache_clear()
    assert s.get_model_context_window("gpt-oss-20b", "nvidia_nim") == 131072
    assert s.get_model_context_window("never-heard-of-it", "nvidia_nim") == 32_000
