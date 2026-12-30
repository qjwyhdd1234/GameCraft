"""Preserve existing fields and HTTP status while normalizing JSON failures."""

from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse as FastAPIJSONResponse, Response
from fastapi.utils import is_body_allowed_for_status_code
from starlette.exceptions import HTTPException


class JSONResponse(FastAPIJSONResponse):
    def render(self, content: Any) -> bytes:
        if self.status_code >= 400 or (isinstance(content, dict) and content.get("ok") is False):
            data = dict(content) if isinstance(content, dict) else {"detail": content}
            detail = data.get("detail")
            error = data.get("error") or data.get("code") or data.get("message")
            if not error and isinstance(detail, str):
                error = detail
            fallback = f"HTTP_{self.status_code}" if self.status_code >= 400 else "REQUEST_FAILED"
            data.update(ok=False, error=error or fallback)
            data.setdefault("detail", data.get("message") or data["error"])
            content = data
        return super().render(content)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        if not is_body_allowed_for_status_code(exc.status_code):
            return Response(status_code=exc.status_code, headers=exc.headers)
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request: Request, exc: RequestValidationError):
        return JSONResponse({"error": "VALIDATION_ERROR", "detail": jsonable_encoder(exc.errors())}, status_code=422)

    @app.exception_handler(PermissionError)
    async def forbidden(_request: Request, exc: PermissionError):
        return JSONResponse({"detail": str(exc) or "Forbidden path"}, status_code=403)

    @app.exception_handler(Exception)
    async def server_error(_request: Request, _exc: Exception):
        return JSONResponse({"detail": "Internal Server Error"}, status_code=500)
