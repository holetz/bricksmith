"""A ``DATABRICKS_CONFIG_FILE`` under a home that does not exist names the setting and the user."""

from __future__ import annotations

import pytest

from bricksmith.env import UnreadableConfigError, require_profile_defined
from bricksmith.portal.config import PortalConfig, profile_state

USER = "nosuchuser-bricksmith"


def test_an_unknown_home_names_the_setting_and_the_user_only(monkeypatch: pytest.MonkeyPatch) -> None:
    value = f"~{USER}/invented-secret-9f3a/cfg"
    with pytest.raises(UnreadableConfigError) as raised:
        require_profile_defined("p", {"DATABRICKS_CONFIG_FILE": value})
    assert raised.value.message == (
        f"DATABRICKS_CONFIG_FILE names the home directory of user '{USER}', which was not found"
    )
    monkeypatch.setenv("DATABRICKS_CONFIG_FILE", value)
    assert profile_state(PortalConfig(profile="p")) == "unread"


def test_a_text_that_no_user_name_can_be_is_not_repeated() -> None:
    with pytest.raises(UnreadableConfigError) as raised:
        require_profile_defined("p", {"DATABRICKS_CONFIG_FILE": "~someone:invented-secret-9f3a@host"})
    assert "invented-secret" not in raised.value.message
