"""Request body size limit, a pure ASGI middleware that runs before routing.

FastAPI reads a body before it checks the token, so without this an anonymous client could make the
server read and hold an unbounded body. The limit is checked twice: by `Content-Length` before
anything is read, and by the bytes actually received (a chunked body has no length header).
"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import AppError, ErrorCode, error_response

# A contract upload holds a file of up to 5 MB (app.extraction.MAX_FILE_BYTES) plus multipart framing.
UPLOAD_LIMIT_BYTES = 6 * 1024 * 1024
JSON_LIMIT_BYTES = 64 * 1024
UPLOAD_PATH = "/contracts"


class _BodyTooLarge(Exception):
    pass


def limit_for(method: str, path: str) -> int:
    return UPLOAD_LIMIT_BYTES if method == "POST" and path.rstrip("/") == UPLOAD_PATH else JSON_LIMIT_BYTES


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        limit = limit_for(scope["method"], scope["path"])
        if _declared_length(scope) > limit:
            await _reject(scope, receive, send)
            return
        started = False
        received = 0
        rejected = False

        async def counting_receive() -> Message:
            nonlocal received, rejected
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    rejected = True
                    raise _BodyTooLarge
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if rejected:
                # The framework turns the failed read into its own error response (a 400 for a body
                # it could not parse); answer with the 413 instead and drop the rest.
                if not started:
                    started = True
                    await _reject(scope, receive, send)
                return
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if not started:
                await tracking_send({"type": "http.response.start"})


def _declared_length(scope: Scope) -> int:
    for name, value in scope["headers"]:
        if name == b"content-length":
            try:
                return int(value)
            except ValueError:
                return 0  # the server rejects a malformed length itself
    return 0


async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
    error = AppError(ErrorCode.REQUEST_TOO_LARGE)
    response = error_response(error.status_code, error.code, error.message)
    response.headers["Connection"] = "close"
    await response(scope, receive, send)
