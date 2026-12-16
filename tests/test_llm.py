import pytest

from seam_diff.llm import FakeClient, FireworksClient, LLMError, Reply


def _client(responses):
    client = FireworksClient("k", "auto")
    sent = []

    def post(payload, timeout_s):
        sent.append(dict(payload))
        outcome = responses.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    client._post = post
    return client, sent


def test_reasoning_effort_is_sent_when_given():
    client, sent = _client([Reply("{}", "m", 0.1)])
    client.chat([{"role": "user", "content": "x"}], reasoning_effort="none")
    assert sent[0]["reasoning_effort"] == "none"


def test_reasoning_effort_is_absent_by_default():
    client, sent = _client([Reply("{}", "m", 0.1)])
    client.chat([{"role": "user", "content": "x"}])
    assert "reasoning_effort" not in sent[0]


def test_http_400_with_reasoning_effort_retries_once_without_it():
    client, sent = _client([LLMError("HTTP 400: unknown field"), Reply("{}", "m", 0.1)])
    reply = client.chat([{"role": "user", "content": "x"}], reasoning_effort="none")
    assert reply.text == "{}"
    assert [("reasoning_effort" in p) for p in sent] == [True, False]


def test_other_errors_are_not_retried_without_the_field():
    client, sent = _client([LLMError("HTTP 401: bad key")])
    with pytest.raises(LLMError):
        client.chat([{"role": "user", "content": "x"}], reasoning_effort="none")
    assert len(sent) == 1


def test_repr_never_shows_the_key():
    assert "fw-SECRET" not in repr(FireworksClient("fw-SECRET", "auto"))


def test_fake_client_records_effort():
    fake = FakeClient(["{}"])
    fake.chat([], reasoning_effort="none")
    assert fake.efforts == ["none"]
