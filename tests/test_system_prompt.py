from pathlib import Path

import pytest
import yaml
from langchain_core.messages import HumanMessage

from app.prompts import (
    PromptConfigurationError,
    build_system_prompt,
    load_restaurant_context,
)


def _write_config(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    return path


def test_prompt_loads_dynamic_restaurant_context(tmp_path: Path):
    config_path = _write_config(
        tmp_path / "client.yaml",
        yaml.safe_dump(
            {
                "restaurant_name": "Saffron Garden",
                "cuisine": "South Indian",
                "opening_hours": "10:30-22:30",
                "timezone": "Asia/Kolkata",
                "available_sections": ["indoor", "garden"],
                "restaurant_policies": ["No outside food", "Smart casual attire"],
                "reservation_restrictions": ["Groups of 8+ should call ahead"],
            }
        ),
    )

    context = load_restaurant_context(config_path)
    prompt = build_system_prompt(config_path)
    messages = prompt.format_messages(messages=[HumanMessage(content="Hello")])
    system_message = messages[0].content

    assert context["restaurant_name"] == "Saffron Garden"
    assert context["cuisine"] == "South Indian"
    assert context["opening_hours"] == "10:30-22:30"
    assert context["available_sections"] == "indoor, garden"
    assert "No outside food" in context["restaurant_policies"]
    assert "Groups of 8+ should call ahead" in context["reservation_restrictions"]
    assert "Saffron Garden" in system_message
    assert "South Indian" in system_message
    assert "10:30-22:30" in system_message
    assert "No outside food" in system_message
    assert "Groups of 8+ should call ahead" in system_message
    assert messages[-1].content == "Hello"


def test_prompt_uses_safe_defaults_for_optional_missing_config(tmp_path: Path):
    minimal = _write_config(
        tmp_path / "minimal.yaml",
        yaml.safe_dump({"client_name": "Demo Client"}),
    )
    context = load_restaurant_context(minimal)

    assert context["restaurant_name"] == "Demo Client"
    assert context["cuisine"] == "Not specified in the client configuration"
    assert context["opening_hours"] == "11:00–23:00 (Asia/Kolkata)"
    assert context["available_sections"] == "indoor, outdoor, AC, family"
    assert "No additional restaurant-specific policies" in context["restaurant_policies"]


def test_prompt_contains_mandatory_operational_and_information_rules():
    messages = build_system_prompt().format_messages(messages=[])
    system_message = messages[0].content

    assert "Always call find_available_tables" in system_message
    assert "Never invent available tables" in system_message
    assert "Parties larger than 10" in system_message
    assert "manager approval" in system_message
    assert "customer's name, phone number, reservation date" in system_message
    assert "only for information that is still missing" in system_message
    assert "Use save_reservation" in system_message
    assert "WebChat and Telegram" in system_message
    assert "do not claim WhatsApp is supported" in system_message


def test_missing_configuration_file_has_meaningful_error(tmp_path: Path):
    with pytest.raises(PromptConfigurationError, match="Unable to read"):
        load_restaurant_context(tmp_path / "missing.yaml")


def test_malformed_yaml_has_meaningful_error(tmp_path: Path):
    config_path = _write_config(tmp_path / "broken.yaml", "restaurant_name: [")

    with pytest.raises(PromptConfigurationError, match="not valid YAML"):
        load_restaurant_context(config_path)


@pytest.mark.parametrize(
    "content",
    ["- not-a-mapping\n", "restaurant_name: 17\n", "available_sections: 17\n"],
)
def test_invalid_configuration_values_are_rejected(tmp_path: Path, content: str):
    config_path = _write_config(tmp_path / "invalid.yaml", content)

    with pytest.raises(PromptConfigurationError):
        load_restaurant_context(config_path)
