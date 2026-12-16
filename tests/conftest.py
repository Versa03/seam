import pytest


@pytest.fixture(autouse=True)
def _no_model_key(monkeypatch):
    """Tests never reach the network: synthesis sees no key unless a test injects a fake client."""
    monkeypatch.delenv("FIREWORKS_API_KEY", raising=False)
