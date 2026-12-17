"""client_ip believes X-Forwarded-For only from a trusted proxy (TRUSTED_PROXIES)."""

import pytest
from starlette.requests import Request

from app.config import Settings
from app.event_limits import client_ip


def request_from(peer: str | None, forwarded: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", forwarded.encode())] if forwarded is not None else []
    scope = {"type": "http", "headers": headers, "client": (peer, 1234) if peer else None}
    return Request(scope)


def test_forwarded_address_is_used_from_a_trusted_proxy():
    assert client_ip(request_from("172.18.0.3", "9.9.9.9, 1.1.1.1"), ("172.16.0.0/12",)) == "1.1.1.1"


def test_a_single_address_entry_matches_exactly():
    assert client_ip(request_from("10.0.0.2", "1.1.1.1"), ("10.0.0.2",)) == "1.1.1.1"
    assert client_ip(request_from("10.0.0.3", "1.1.1.1"), ("10.0.0.2",)) == "10.0.0.3"


def test_forwarded_header_is_ignored_from_any_other_peer():
    assert client_ip(request_from("203.0.113.5", "1.1.1.1"), ("172.16.0.0/12",)) == "203.0.113.5"


def test_forwarded_header_is_ignored_without_trusted_proxies():
    assert client_ip(request_from("172.18.0.3", "1.1.1.1")) == "172.18.0.3"


def test_trusted_proxy_without_the_header_gives_its_own_address():
    assert client_ip(request_from("172.18.0.3"), ("172.16.0.0/12",)) == "172.18.0.3"


def test_missing_peer_and_unparseable_peer_are_not_trusted():
    assert client_ip(request_from(None, "1.1.1.1"), ("0.0.0.0/0",)) == ""
    assert client_ip(request_from("testclient", "1.1.1.1"), ("0.0.0.0/0",)) == "testclient"


def test_trusted_proxies_are_read_from_settings_input():
    base = {"DATABASE_URL": "x"}
    assert Settings.from_env(base).trusted_proxies == ()
    parsed = Settings.from_env(base | {"TRUSTED_PROXIES": " 172.16.0.0/12 , 10.0.0.2 ,"})
    assert parsed.trusted_proxies == ("172.16.0.0/12", "10.0.0.2")


def test_a_malformed_trusted_proxy_stops_the_start():
    with pytest.raises(ValueError, match="TRUSTED_PROXIES"):
        Settings.from_env({"DATABASE_URL": "x", "TRUSTED_PROXIES": "not-an-ip"})
