"""#405 f3: the owner's [voice] dispatcher switch takes only true or false."""

import pytest

from claude_voice import config


def load(tmp_path, text):
    f = tmp_path / "config.toml"
    f.write_text(text, encoding="utf-8", newline="")
    return config.load(f, env={"HOME": str(tmp_path)})


def test_the_dispatcher_is_on_by_default(tmp_path):
    assert config.load(tmp_path / "none.toml", env={"HOME": str(tmp_path)}).voice.dispatcher is True


@pytest.mark.parametrize("value", [True, False])
def test_the_owner_can_turn_the_dispatcher_on_or_off(tmp_path, value):
    assert load(tmp_path, f"[voice]\ndispatcher = {str(value).lower()}\n").voice.dispatcher is value


@pytest.mark.parametrize("value", ['"false"', '"no"', "0", "1"])
def test_a_voice_dispatcher_that_is_not_true_or_false_is_refused(tmp_path, value):
    with pytest.raises(config.ConfigError, match=r"\[voice\] dispatcher"):
        load(tmp_path, f"[voice]\ndispatcher = {value}\n")


def test_the_voice_section_is_shown_in_the_settings_sample():
    assert "[voice]" in config.__doc__ and "dispatcher = true" in config.__doc__
