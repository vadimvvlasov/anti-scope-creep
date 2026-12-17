"""Application settings, read from environment variables."""

import logging
import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field
from ipaddress import ip_network

logger = logging.getLogger(__name__)

DEFAULT_CORS_ORIGINS = ("http://localhost:8080", "http://localhost:5173")
SUPPORTED_ANALYZERS = ("stub", "groq", "local")
SUPPORTED_REASONING_EFFORTS = ("low", "medium", "high")
# Deployed images carry their tag (sha-<7 hex>) in APP_VERSION; everything else is "local".
DEFAULT_VERSION = "local"


@dataclass(frozen=True)
class Settings:
    jwt_secret: str
    database_url: str = ""
    analysis_stale_after_seconds: int = 600
    # A start of the backend takes up again an analysis that a shutdown interrupted, at most this many
    # times in a row; 0 turns it off (the stale rule then fails the contract). docs/spec.md "Stale analysis rule".
    analysis_max_resumes: int = 3
    # Per-user caps (security finding MR-2); 0 turns a cap off. Running: analyses in progress
    # at once. Daily: analyses started (upload or retry) in a rolling 24 hours.
    analysis_max_running_per_user: int = 1
    analysis_daily_limit_per_user: int = 5
    # Login and registration attempt limits (app/auth_limits.py); 0 turns a limit off.
    auth_login_per_ip: int = 20
    auth_login_failures_per_email: int = 5
    auth_register_per_ip: int = 5
    # Peers (CIDRs) whose X-Forwarded-For is believed, i.e. the reverse proxy; empty: the header is ignored.
    trusted_proxies: tuple[str, ...] = ()
    analyzer: str = "stub"
    cors_origins: tuple[str, ...] = DEFAULT_CORS_ORIGINS
    seed_demo_data: bool = False
    version: str = DEFAULT_VERSION
    # Groq (docs/architecture.md, section 4). The key never appears in repr or logs.
    groq_api_key: str = field(default="", repr=False)
    groq_model: str = "openai/gpt-oss-120b"
    # medium: fewer false alarms than low on the freelance eval set for about 19% more tokens
    # (docs/eval.md, Providers).
    groq_reasoning_effort: str = "medium"
    groq_tokens_per_minute: int = 8_000
    groq_requests_per_minute: int = 30
    # Local OpenAI-compatible server (PolyStrata's strata-qwen4, docs/self-host.md, section 8). It accepts only
    # reasoning effort medium; a model that thinks needs minutes and a large output budget (docs/eval.md).
    local_api_url: str = ""
    local_model: str = "qwen4-35b-a3b-ud-iq4_xs"
    local_api_key: str = field(default="", repr=False)
    local_timeout_seconds: float = 900.0
    local_max_output_tokens: int = 16_000
    # Qwen4 passed the eval gate with the whole contract in one request, not with 12,000-character chunks
    # (docs/eval.md, "Result, Qwen4 whole contract"); a longer contract is still split at this size.
    local_chunk_chars: int = 60_000
    # OTLP endpoint (docs/architecture.md, section 6); empty keeps telemetry export off.
    otel_endpoint: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Settings":
        analyzer = env.get("ANALYZER", "stub")
        if analyzer not in SUPPORTED_ANALYZERS:
            raise ValueError(f"Unsupported ANALYZER {analyzer!r}; expected one of {SUPPORTED_ANALYZERS}")
        if analyzer == "groq" and not env.get("GROQ_API_KEY", "").strip():
            raise ValueError("ANALYZER=groq requires GROQ_API_KEY")
        if analyzer == "local" and not env.get("LOCAL_API_URL", "").strip():
            raise ValueError("ANALYZER=local requires LOCAL_API_URL")
        reasoning_effort = env.get("GROQ_REASONING_EFFORT", "").strip() or "medium"
        if reasoning_effort not in SUPPORTED_REASONING_EFFORTS:
            raise ValueError(
                f"Unsupported GROQ_REASONING_EFFORT {reasoning_effort!r}; expected one of {SUPPORTED_REASONING_EFFORTS}"
            )
        return cls(
            jwt_secret=_jwt_secret(env),
            database_url=_database_url(env),
            analysis_stale_after_seconds=int(env.get("ANALYSIS_STALE_AFTER_SECONDS", "600")),
            analysis_max_resumes=int(env.get("ANALYSIS_MAX_RESUMES", "3")),
            analysis_max_running_per_user=int(env.get("ANALYSIS_MAX_RUNNING_PER_USER", "1")),
            analysis_daily_limit_per_user=int(env.get("ANALYSIS_DAILY_LIMIT_PER_USER", "5")),
            auth_login_per_ip=int(env.get("AUTH_LOGIN_PER_IP", "20")),
            auth_login_failures_per_email=int(env.get("AUTH_LOGIN_FAILURES_PER_EMAIL", "5")),
            auth_register_per_ip=int(env.get("AUTH_REGISTER_PER_IP", "5")),
            trusted_proxies=_trusted_proxies(env.get("TRUSTED_PROXIES", "")),
            analyzer=analyzer,
            cors_origins=_split_origins(env.get("CORS_ORIGINS")),
            seed_demo_data=_parse_bool(env.get("SEED_DEMO_DATA", "false")),
            version=env.get("APP_VERSION", "").strip() or DEFAULT_VERSION,
            groq_api_key=env.get("GROQ_API_KEY", "").strip(),
            groq_model=env.get("GROQ_MODEL", "").strip() or "openai/gpt-oss-120b",
            groq_reasoning_effort=reasoning_effort,
            groq_tokens_per_minute=int(env.get("GROQ_TOKENS_PER_MINUTE", "8000")),
            groq_requests_per_minute=int(env.get("GROQ_REQUESTS_PER_MINUTE", "30")),
            otel_endpoint=env.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip(),
            **_local_settings(env),
        )


def _trusted_proxies(raw: str) -> tuple[str, ...]:
    """TRUSTED_PROXIES: comma-separated IPs or CIDRs; a malformed entry stops the start."""
    entries = tuple(part.strip() for part in raw.split(",") if part.strip())
    for entry in entries:
        try:
            ip_network(entry, strict=False)
        except ValueError:
            raise ValueError(f"Invalid TRUSTED_PROXIES entry {entry!r}; expected an IP address or a CIDR") from None
    return entries


def _local_settings(env: Mapping[str, str]) -> dict:
    """LOCAL_* variables; empty values keep the defaults."""
    values = {"local_api_url": env.get("LOCAL_API_URL", "").strip(),
              "local_api_key": env.get("LOCAL_API_KEY", "").strip()}
    if model := env.get("LOCAL_MODEL", "").strip():
        values["local_model"] = model
    if timeout := env.get("LOCAL_TIMEOUT", "").strip():
        values["local_timeout_seconds"] = float(timeout)
    if budget := env.get("LOCAL_MAX_OUTPUT_TOKENS", "").strip():
        values["local_max_output_tokens"] = int(budget)
    if chunk := env.get("LOCAL_CHUNK_CHARS", "").strip():
        values["local_chunk_chars"] = _positive_int("LOCAL_CHUNK_CHARS", chunk)
    return values


def _positive_int(name: str, raw: str) -> int:
    """A positive integer, or a start failure that names the variable."""
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        raise ValueError(f"{name} must be a positive integer, got {raw!r}")
    return value


def migrations_database_url(env: Mapping[str, str] = os.environ) -> str:
    """The URL Alembic migrates: MIGRATIONS_DATABASE_URL if set, otherwise DATABASE_URL.

    On Neon the application uses the pooled endpoint (PgBouncer, transaction mode),
    which cannot run migrations; MIGRATIONS_DATABASE_URL points at the direct endpoint.
    """
    return env.get("MIGRATIONS_DATABASE_URL", "").strip() or _database_url(env)


def _database_url(env: Mapping[str, str]) -> str:
    url = env.get("DATABASE_URL", "").strip()
    if not url:
        raise ValueError("DATABASE_URL is not set, e.g. postgresql+psycopg://user:password@localhost:5432/asc")
    return url


def _jwt_secret(env: Mapping[str, str]) -> str:
    secret = env.get("JWT_SECRET", "")
    if secret:
        if len(secret.encode()) < 32:
            logger.warning("JWT_SECRET is shorter than 32 bytes; use a longer random value.")
        return secret
    logger.warning("JWT_SECRET is not set; using a random secret. Tokens will not survive a restart.")
    return secrets.token_urlsafe(32)


def _split_origins(raw: str | None) -> tuple[str, ...]:
    if raw is None:
        return DEFAULT_CORS_ORIGINS
    return tuple(origin.strip() for origin in raw.split(",") if origin.strip())


def _parse_bool(raw: str) -> bool:
    return raw.strip().lower() in {"1", "true", "yes", "on"}
