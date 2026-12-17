"""ANALYZER=local: settings, and a full analysis against a fake OpenAI-compatible server."""

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.analyzer import build_analyzer
from app.config import Settings
from app.groq_analyzer import GroqAnalyzer
from app.pseudonymize import pseudonymize

CONTRACT = (
    "This Services Agreement sets out how the work is done and paid.\n\n"
    "Invoices are payable within 90 days of receipt.\n\n"
    "Either party may end this Agreement with 30 days written notice.\n"
)
QUOTE = "Invoices are payable within 90 days of receipt."
FINDING = {"category": "unfavorable_payment_terms", "risk_level": "high", "quoted_text": QUOTE,
           "explanation": "You wait three months for your money.",
           "suggested_change": "Invoices are payable within 30 days of receipt."}
EMAIL = {"subject": "Payment terms", "body": "Hi,\n- Could we move to 30-day payment terms?\nThanks"}


def _answer(content: dict) -> dict:
    return {"choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}}


class _FakeLlamaServer(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        schema = body["response_format"]["json_schema"]["name"]
        content = {"findings": [FINDING]} if schema == "contract_findings" else EMAIL
        payload = json.dumps(_answer(content)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:
        pass


@pytest.fixture
def fake_server() -> Iterator[str]:
    _FakeLlamaServer.requests = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeLlamaServer)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1/chat/completions"
    server.shutdown()
    server.server_close()


def test_local_needs_a_url_at_startup():
    with pytest.raises(ValueError, match="LOCAL_API_URL"):
        Settings.from_env({"DATABASE_URL": "x", "ANALYZER": "local"})


def test_local_settings_defaults_and_overrides():
    env = {"DATABASE_URL": "x", "ANALYZER": "local", "LOCAL_API_URL": " http://llm:8080/v1/chat/completions "}
    settings = Settings.from_env(env)
    assert settings.analyzer == "local"
    assert settings.local_api_url == "http://llm:8080/v1/chat/completions"
    assert (settings.local_model, settings.local_timeout_seconds, settings.local_max_output_tokens) == (
        "qwen4-35b-a3b-ud-iq4_xs", 900.0, 16_000)
    assert settings.local_chunk_chars == 60_000
    custom = Settings.from_env({**env, "LOCAL_MODEL": "other", "LOCAL_TIMEOUT": "120", "LOCAL_MAX_OUTPUT_TOKENS": "8000",
                                "LOCAL_CHUNK_CHARS": "30000"})
    assert (custom.local_model, custom.local_timeout_seconds, custom.local_max_output_tokens) == ("other", 120.0, 8000)
    assert custom.local_chunk_chars == 30_000


@pytest.mark.parametrize("raw", ["0", "-5", "lots"])
def test_local_chunk_chars_must_be_a_positive_integer(raw):
    env = {"DATABASE_URL": "x", "ANALYZER": "local", "LOCAL_API_URL": "http://llm", "LOCAL_CHUNK_CHARS": raw}
    with pytest.raises(ValueError, match="LOCAL_CHUNK_CHARS"):
        Settings.from_env(env)


def _contract_of(chars: int) -> str:
    """QUOTE followed by paragraphs of filler, exactly `chars` characters long."""
    paragraph = ("The parties agree to cooperate in good faith on every deliverable. " * 15).strip()
    text = QUOTE
    while len(text) + 2 + len(paragraph) <= chars - 3:
        text += "\n\n" + paragraph
    return text + "\n\n" + "x" * (chars - len(text) - 2)


def _findings_requests() -> list[dict]:
    return [r for r in _FakeLlamaServer.requests
            if r["body"]["response_format"]["json_schema"]["name"] == "contract_findings"]


def _local_settings(url: str) -> Settings:
    return Settings(jwt_secret="x", analyzer="local", analysis_stale_after_seconds=1800, local_api_url=url)


def test_local_sends_a_contract_up_to_60000_chars_in_one_request(fake_server):
    contract = _contract_of(60_000)
    assert len(contract) == 60_000
    build_analyzer(_local_settings(fake_server)).analyze(contract)
    assert len(_findings_requests()) == 1


def test_placeholders_do_not_push_a_contract_that_fits_into_a_second_chunk(fake_server):
    emails = "\n\n".join(f"Notices to a{i}@x.io are valid." for i in range(40))
    contract = emails + "\n\n" + _contract_of(60_000 - len(emails) - 2)
    assert len(contract) == 60_000
    assert len(pseudonymize(contract)[0]) > 60_000
    build_analyzer(_local_settings(fake_server)).analyze(contract)
    assert len(_findings_requests()) == 1


def test_local_splits_a_longer_contract_into_chunks_of_that_size(fake_server):
    build_analyzer(_local_settings(fake_server)).analyze(_contract_of(150_000))
    sent = _findings_requests()
    assert len(sent) == 3
    assert min(len(r["body"]["messages"][-1]["content"]) for r in sent[:2]) > 50_000


def test_local_key_is_not_in_repr():
    settings = Settings(jwt_secret="x", analyzer="local", local_api_url="http://llm", local_api_key="secret-key")
    assert "secret-key" not in repr(settings)


def test_local_analyzer_runs_a_full_analysis_on_the_fake_server(fake_server):
    analyzer = build_analyzer(Settings(jwt_secret="x", analyzer="local", analysis_stale_after_seconds=1800, local_api_url=fake_server))
    assert isinstance(analyzer, GroqAnalyzer)
    result = analyzer.analyze(CONTRACT)
    assert [(f.category.value, f.risk_level.value, f.quoted_text) for f in result.findings] == [
        ("unfavorable_payment_terms", "high", QUOTE)]
    assert result.email_draft is not None and result.email_draft.subject == "Payment terms"
    sent = _FakeLlamaServer.requests
    assert [r["body"]["response_format"]["json_schema"]["name"] for r in sent] == ["contract_findings", "client_email"]
    first = sent[0]
    assert first["path"] == "/v1/chat/completions"
    assert first["auth"] == "Bearer none"
    assert (first["body"]["model"], first["body"]["reasoning_effort"], first["body"]["max_completion_tokens"]) == (
        "qwen4-35b-a3b-ud-iq4_xs", "medium", 16_000)


def test_local_api_key_is_sent_when_set(fake_server):
    settings = Settings(jwt_secret="x", analyzer="local", analysis_stale_after_seconds=1800, local_api_url=fake_server, local_api_key="k")
    build_analyzer(settings).analyze(CONTRACT)
    assert {r["auth"] for r in _FakeLlamaServer.requests} == {"Bearer k"}


def test_local_client_fails_fast_instead_of_waiting_for_retries():
    settings = Settings(jwt_secret="x", analyzer="local", local_api_url="http://llm", local_timeout_seconds=600, analysis_stale_after_seconds=1800)
    client = build_analyzer(settings)._client
    assert client._retry_read_timeouts is False
    timeout = client._http.timeout
    assert (timeout.read, timeout.connect) == (600, 10.0)
