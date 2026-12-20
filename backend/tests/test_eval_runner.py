import json

import pytest

from app.errors import AppError, ErrorCode
from app.groq_client import GroqError, GroqResult
from evaluation import runner


class FakeClient:
    """Answers the findings call with one quote from the contract (or an invented one) and the email call."""

    def __init__(self, quote):
        self.quote = quote

    def complete_json(self, messages, schema_name, schema):
        if schema_name == "client_email":
            return GroqResult({"subject": "Changes", "body": "Please consider the changes."}, 50)
        finding = {"category": "unfavorable_payment_terms", "risk_level": "high", "quoted_text": self.quote,
                   "explanation": "Long payment term.", "suggested_change": "Net 30."}
        return GroqResult({"findings": [finding]}, 1000)


@pytest.fixture
def p1():
    return next(r for r in runner.load_gold("freelance") if r["id"] == "freelance:P1")


def test_a_found_quote_is_kept_with_offsets_and_calls_are_recorded(p1):
    entry = runner.analyze_record(p1, FakeClient("Invoices are payable Net 90."))
    [finding] = entry["findings"]
    assert finding["start"] is not None and finding["risk_level"] == "high" and entry["email"]
    assert [c["schema"] for c in entry["calls"]][-1] == "client_email" and not entry["dropped"]


def test_an_invented_quote_is_dropped_with_its_reason(p1):
    entry = runner.analyze_record(p1, FakeClient("Payment is due in 365 days."))
    assert entry["findings"] == [] and {"category": "unfavorable_payment_terms", "reason": "quote_not_found"} in entry["dropped"]


def test_run_caches_each_contract_and_skips_it_next_time(tmp_path, monkeypatch, p1):
    monkeypatch.setattr(runner, "load_gold", lambda name: [p1])
    assert runner.run("freelance", tmp_path, FakeClient("Invoices are payable Net 90."), log=lambda _: None) == 1
    assert runner.run("freelance", tmp_path, FakeClient("x"), log=lambda _: None) == 0
    cached = json.loads(runner.cache_path(tmp_path, p1["id"]).read_text())
    assert cached["id"] == "freelance:P1" and len(cached["findings"]) == 1


class RejectingClient:
    def __init__(self, message):
        self.message = message

    def complete_json(self, messages, schema_name, schema):
        raise GroqError(self.message)


def test_groq_rejecting_invalid_json_is_cached_as_a_model_failure(p1):
    entry = runner.analyze_record(p1, RejectingClient("Groq returned HTTP 400: Failed to validate JSON. Please adjust your prompt."))
    assert entry["error"]["type"] == "invalid_json" and "findings" not in entry


def test_output_cut_twice_is_cached_as_a_model_failure(p1):
    entry = runner.analyze_record(p1, RejectingClient("Groq output was cut at max_completion_tokens=4000"))
    assert entry["error"]["type"] == "truncated" and "findings" not in entry


def test_each_call_records_its_output_tokens_budget_and_finish_reason(p1):
    class Reporting(FakeClient):
        def complete_json(self, messages, schema_name, schema):
            content = super().complete_json(messages, schema_name, schema).content
            return GroqResult(content, 1000, completion_tokens=250, finish_reason="stop", max_completion_tokens=2_000,
                              prompt_tokens=700)

    entry = runner.analyze_record(p1, Reporting("Invoices are payable Net 90."))
    call = entry["calls"][0]
    assert (call["output_tokens"], call["output_budget"], call["finish_reason"]) == (250, 2_000, "stop")
    assert call["prompt_tokens"] == 700


def test_other_provider_errors_stop_the_run(p1):
    with pytest.raises(GroqError):
        runner.analyze_record(p1, RejectingClient("Groq returned HTTP 429: rate limit"))


class SizeClient(FakeClient):
    """Records the length of every findings request."""

    def __init__(self):
        super().__init__("x")
        self.sizes = []

    def complete_json(self, messages, schema_name, schema):
        if schema_name != "client_email":
            self.sizes.append(len(messages[-1]["content"]))
        return super().complete_json(messages, schema_name, schema)


def test_chunk_size_is_passed_to_the_analyzer(p1):
    small, whole = SizeClient(), SizeClient()
    runner.analyze_record(p1, small, max_chunk_chars=500)
    runner.analyze_record(p1, whole, max_chunk_chars=60_000)
    assert len(small.sizes) > 1 and len(whole.sizes) == 1


class PromptClient(FakeClient):
    """Records the system prompt of every findings request."""

    def __init__(self):
        super().__init__("x")
        self.prompts = set()

    def complete_json(self, messages, schema_name, schema):
        if schema_name == "contract_findings":
            self.prompts.add(messages[0]["content"])
        return super().complete_json(messages, schema_name, schema)


def test_another_findings_prompt_reaches_the_model(p1):
    client = PromptClient()
    runner.analyze_record(p1, client, findings_prompt="Find nothing.")
    assert client.prompts == {"Find nothing."}


def test_gemini_client_uses_its_key_model_endpoint_and_output_limit():
    from evaluation.__main__ import llm_client

    client = llm_client("gemini", 8_000, env={"GEMINI_API_KEY": "test-key", "GEMINI_MODEL": "gemini-3.1-flash-lite"})
    assert client._api_url.startswith("https://generativelanguage.googleapis.com/v1beta/openai/")
    assert client._model == "gemini-3.1-flash-lite" and client._max_completion_tokens == 8_000
    assert client._limiter._capacity == (250_000.0, 10.0) and client._temperature is None
    assert llm_client("gemini", env={"GEMINI_API_KEY": "test-key"}, temperature=0.0)._temperature == 0.0
    assert client._reasoning_effort == "low"
    assert llm_client("groq", env={"GROQ_API_KEY": "test-key"}, reasoning_effort="medium")._reasoning_effort == "medium"


def test_local_client_needs_no_key_and_waits_long():
    from evaluation.__main__ import llm_client

    client = llm_client("local", 16_000, env={}, reasoning_effort="medium")
    assert client._api_url == "http://127.0.0.1:8081/v1/chat/completions"
    assert client._model == "muse-glimmer-1.5-30b" and client._max_completion_tokens == 16_000
    assert client._headers == {"Authorization": "Bearer none"} and client._reasoning_effort == "medium"
    assert client._http.timeout.read == 900.0

    tuned = llm_client("local", env={"LOCAL_API_URL": "http://127.0.0.1:9000/v1/chat/completions",
                                     "LOCAL_API_KEY": "k", "LOCAL_TIMEOUT": "120"})
    assert tuned._api_url.endswith(":9000/v1/chat/completions") and tuned._headers["Authorization"] == "Bearer k"
    assert tuned._http.timeout.read == 120.0


def test_cloud_providers_still_need_a_key_and_keep_a_short_timeout():
    from evaluation.__main__ import llm_client

    with pytest.raises(KeyError):
        llm_client("gemini", env={})
    assert llm_client("groq", env={"GROQ_API_KEY": "k"})._http.timeout.read == 60.0


def test_groq_stays_the_default_provider():
    from evaluation.__main__ import llm_client

    client = llm_client(env={"GROQ_API_KEY": "test-key"})
    assert "api.groq.com" in client._api_url and client._model == "openai/gpt-oss-120b"
    assert client._max_completion_tokens == 2_000 and client._limiter._capacity == (8_000.0, 30.0)


def test_the_product_text_limit_applies_unless_a_run_raises_it(p1):
    from app.errors import AppError

    with pytest.raises(AppError):
        runner.analyze_record(p1, FakeClient("Invoices are payable Net 90."), max_text_chars=1_000)
    entry = runner.analyze_record(p1, FakeClient("Invoices are payable Net 90."), max_text_chars=150_000)
    assert entry["findings"]
    assert len(runner.contract_text(p1, max_chars=None)) == entry["chars"]


def test_the_long_held_out_set_is_known_but_not_run_by_default():
    from evaluation.__main__ import DEFAULT_SETS, SETS

    assert "cuad-holdout-long" in SETS and "cuad-holdout-long" not in DEFAULT_SETS
    assert all(len(r["id"]) for r in runner.load_gold("cuad-holdout-long"))


@pytest.fixture
def short_and_long(monkeypatch):
    """Two real contracts and a limit between their lengths."""
    by_length = sorted(runner.load_gold("freelance"), key=lambda r: len(runner.contract_text(r, max_chars=None)))
    short, long = by_length[0], by_length[-1]
    limit = len(runner.contract_text(short, max_chars=None))
    assert limit < len(runner.contract_text(long, max_chars=None))
    monkeypatch.setattr(runner, "load_gold", lambda name: [long, short])
    return short, long, limit


def test_a_contract_above_the_limit_stops_the_run(tmp_path, short_and_long):
    _, _, limit = short_and_long
    with pytest.raises(AppError) as stopped:
        runner.run("freelance", tmp_path, FakeClient("x"), log=lambda _: None, max_text_chars=limit)
    assert stopped.value.code == ErrorCode.CONTRACT_TOO_LARGE


def test_skip_too_large_leaves_the_contract_out_and_analyzes_the_rest(tmp_path, short_and_long):
    short, long, limit = short_and_long
    lines: list[str] = []
    done = runner.run("freelance", tmp_path, FakeClient("x"), log=lines.append, max_text_chars=limit, skip_too_large=True)
    assert done == 1
    assert runner.cache_path(tmp_path, short["id"]).exists() and not runner.cache_path(tmp_path, long["id"]).exists()
    assert "skipped" in lines[0] and lines[0].startswith(long["id"][:70])


def test_skip_too_large_does_not_hide_other_errors(tmp_path, p1, monkeypatch):
    monkeypatch.setattr(runner, "load_gold", lambda name: [p1])
    with pytest.raises(GroqError):
        runner.run("freelance", tmp_path, RejectingClient("Groq returned HTTP 429: rate limit"), log=lambda _: None,
                   skip_too_large=True)
