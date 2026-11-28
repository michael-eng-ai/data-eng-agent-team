import pytest

from de_team.config import ConfigError, load_config, missing_keys, provider_family


def test_default_config_is_cross_provider():
    cfg = load_config("config/agents.yaml")
    assert set(cfg.agents) == {"etl", "sql_dbt", "data_quality", "orchestration", "cloud_infra", "docs"}
    for a in cfg.agents.values():
        assert provider_family(a.model) != provider_family(a.reviewer)


@pytest.mark.parametrize("model,family", [
    ("anthropic/claude-opus-5-5", "anthropic"),
    ("openrouter/anthropic/claude-fable-5.2", "anthropic"),
    ("openrouter/google/gemini-4-hydrogen", "gemini"),
    ("gemini/gemini-pro-latest", "gemini"),
    ("ollama/llama3.1:8b", "ollama:llama"),
    ("gpt-6.2-sol", "openai"),
])
def test_provider_family(model, family):
    assert provider_family(model) == family


def test_same_provider_reviewer_fails(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("lead: {model: openai/x}\nagents:\n  etl: {description: d, model: openai/a, reviewer: openai/b}\n")
    with pytest.raises(ConfigError, match="different provider"):
        load_config(p)


def test_openrouter_same_vendor_fails(tmp_path):
    p = tmp_path / "a.yaml"
    p.write_text("lead: {model: openai/x}\nagents:\n  etl: {description: d, model: anthropic/a, "
                 "reviewer: openrouter/anthropic/b}\n")
    with pytest.raises(ConfigError):
        load_config(p)


def test_env_override(monkeypatch):
    monkeypatch.setenv("ETL_REVIEWER", "openai/gpt-6.2-sol")  # same family as ETL author -> must fail
    with pytest.raises(ConfigError):
        load_config("config/agents.yaml")


def test_missing_keys_reported():
    cfg = load_config("config/agents.yaml")
    assert set(missing_keys(cfg)) == {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY"}
    with pytest.raises(ConfigError, match="Missing API keys"):
        load_config("config/agents.yaml", check_keys=True)
