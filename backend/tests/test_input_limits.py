"""Input limits: request body size, multipart parts, credential lengths, PDF pages, demo seed default."""

import io

from pypdf import PdfWriter

from app.body_limit import JSON_LIMIT_BYTES, UPLOAD_LIMIT_BYTES
from app.config import Settings
from app.extraction import MAX_PDF_PAGES
from tests.conftest import assert_error
from tests.pdf_factory import text_pdf
from tests.samples import ENGLISH_CONTRACT, TEST_JWT_SECRET


def pdf_with_pages(pages: int, text: str = "x") -> bytes:
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=595, height=842)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


# -- body size ----------------------------------------------------------------------


def test_json_body_over_limit_is_rejected_by_content_length(client):
    body = b'{"email": "a@example.com", "password": "' + b"x" * JSON_LIMIT_BYTES + b'"}'
    response = client.post("/auth/login", content=body, headers={"Content-Type": "application/json"})

    assert_error(response, 413, "REQUEST_TOO_LARGE")


def test_chunked_json_body_over_limit_is_rejected_by_bytes_received(client):
    def chunks():
        for _ in range(JSON_LIMIT_BYTES // 1024 + 2):
            yield b" " * 1024

    response = client.post("/auth/login", content=chunks(), headers={"Content-Type": "application/json"})

    assert_error(response, 413, "REQUEST_TOO_LARGE")


def test_upload_body_over_limit_is_rejected_before_authentication(client):
    files = {"file": ("big.txt", b"a" * UPLOAD_LIMIT_BYTES, "text/plain")}
    response = client.post("/contracts", files=files)  # no token on purpose

    assert_error(response, 413, "REQUEST_TOO_LARGE")


def test_upload_limit_leaves_room_for_a_file_of_5_mb(harness, auth_headers):
    harness.use_recording_runner()
    data = ENGLISH_CONTRACT.encode() + b" " * (5_242_880 - len(ENGLISH_CONTRACT))
    response = harness.client.post(
        "/contracts", files={"file": ("a.txt", data, "text/plain")}, headers=auth_headers
    )

    assert response.status_code == 202, response.text


def test_json_route_limit_is_smaller_than_the_upload_limit(harness, auth_headers):
    body = {"title": "t" * (JSON_LIMIT_BYTES + 1)}
    response = harness.client.patch(
        "/contracts/00000000-0000-0000-0000-000000000000", json=body, headers=auth_headers
    )

    assert_error(response, 413, "REQUEST_TOO_LARGE")


def test_rejection_keeps_cors_headers(client):
    response = client.post(
        "/auth/login",
        content=b" " * (JSON_LIMIT_BYTES + 1),
        headers={"Content-Type": "application/json", "Origin": "http://localhost:5173"},
    )

    assert response.status_code == 413
    assert response.headers["access-control-allow-origin"] == "http://localhost:5173"


# -- multipart parts ----------------------------------------------------------------


def test_upload_with_two_files_is_rejected(harness, auth_headers):
    files = [("file", ("a.txt", b"one", "text/plain")), ("file", ("b.txt", b"two", "text/plain"))]
    response = harness.client.post("/contracts", files=files, headers=auth_headers)

    assert_error(response, 422, "VALIDATION_ERROR")


def test_upload_with_many_fields_is_rejected(harness, auth_headers):
    data = {f"field{i}": "v" for i in range(20)} | {"text": ENGLISH_CONTRACT, "title": "T"}
    response = harness.client.post("/contracts", data=data, headers=auth_headers)

    assert_error(response, 422, "VALIDATION_ERROR")


# -- credentials --------------------------------------------------------------------


def test_register_rejects_a_password_over_128_characters(client):
    response = client.post("/auth/register", json={"email": "a@example.com", "password": "p" * 129})

    assert_error(response, 422, "VALIDATION_ERROR")


def test_register_accepts_a_password_of_128_characters(client):
    response = client.post("/auth/register", json={"email": "a@example.com", "password": "p" * 128})

    assert response.status_code == 201


def test_login_rejects_a_password_over_128_characters(client):
    response = client.post("/auth/login", json={"email": "a@example.com", "password": "p" * 129})

    assert_error(response, 422, "VALIDATION_ERROR")


def test_login_rejects_an_email_over_254_characters(client):
    response = client.post("/auth/login", json={"email": "a" * 250 + "@example.com", "password": "password123"})

    assert_error(response, 422, "VALIDATION_ERROR")


# -- PDF pages and text cap ----------------------------------------------------------


def test_pdf_over_the_page_limit_is_rejected(harness, auth_headers):
    response = harness.client.post(
        "/contracts",
        files={"file": ("long.pdf", pdf_with_pages(MAX_PDF_PAGES + 1), "application/pdf")},
        headers=auth_headers,
    )

    assert_error(response, 422, "PDF_TOO_MANY_PAGES")


def test_pdf_at_the_page_limit_is_read(harness, auth_headers):
    response = harness.client.post(
        "/contracts",
        files={"file": ("ok.pdf", pdf_with_pages(MAX_PDF_PAGES), "application/pdf")},
        headers=auth_headers,
    )

    assert_error(response, 422, "PDF_TEXT_EXTRACTION_FAILED")  # blank pages: past the page check


def test_pdf_extraction_stops_once_the_text_passes_the_limit(monkeypatch):
    from app import extraction

    calls = []

    class Page:
        def extract_text(self):
            calls.append(1)
            return "a" * 30_000

    class Reader:
        is_encrypted = False
        pages = [Page() for _ in range(40)]

    monkeypatch.setattr(extraction, "PdfReader", lambda _: Reader())
    text = extraction._extract_pdf(text_pdf("x"))  # the long text is rejected later, by check_text

    assert len(calls) == 2  # 30k + 30k already passes 60k
    assert len(text) > extraction.MAX_TEXT_CHARS


# -- demo seed ------------------------------------------------------------------------


def test_demo_seed_is_off_by_default():
    assert Settings(jwt_secret=TEST_JWT_SECRET).seed_demo_data is False
    assert Settings.from_env({"DATABASE_URL": "x", "JWT_SECRET": TEST_JWT_SECRET}).seed_demo_data is False
    assert Settings.from_env(
        {"DATABASE_URL": "x", "JWT_SECRET": TEST_JWT_SECRET, "SEED_DEMO_DATA": "true"}
    ).seed_demo_data is True
