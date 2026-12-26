"""Where the Anthropic key comes from: the local env, or SSM on Lambda (src/chat/llm.py)."""

import boto3
import pytest

from src.chat.llm import api_key_from_ssm

PARAM = "/deepsets/chat/anthropic-api-key"


class FakeSsm:
    def __init__(self, value: str):
        self.value = value
        self.asked: dict[str, object] = {}

    def get_parameter(self, **kwargs: object) -> dict:
        self.asked = kwargs
        return {"Parameter": {"Value": self.value}}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY_PARAM", raising=False)


def fake_ssm(monkeypatch, value: str) -> FakeSsm:
    ssm = FakeSsm(value)
    monkeypatch.setattr(boto3, "client", lambda service: ssm if service == "ssm" else None)
    return ssm


def test_no_parameter_leaves_the_key_to_the_sdk():
    assert api_key_from_ssm() is None  # the SDK then reads ANTHROPIC_API_KEY itself


def test_a_local_key_wins_and_ssm_is_not_called(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-local")
    monkeypatch.setenv("ANTHROPIC_API_KEY_PARAM", PARAM)
    monkeypatch.setattr(boto3, "client", lambda service: pytest.fail("SSM should not be called"))
    assert api_key_from_ssm() is None


def test_the_parameter_is_read_decrypted_and_cleaned(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY_PARAM", PARAM)
    ssm = fake_ssm(monkeypatch, chr(0xFEFF) + "sk-from-ssm \r\n")  # BOM + whitespace from a pipe
    assert api_key_from_ssm() == "sk-from-ssm"
    assert ssm.asked == {"Name": PARAM, "WithDecryption": True}
