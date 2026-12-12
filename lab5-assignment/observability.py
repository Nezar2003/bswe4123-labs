
import json
import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


logger = logging.getLogger("observability")
logger.setLevel(logging.INFO)

if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)


def log_json(data):
    logger.info(json.dumps(data, default=str))


def setup_observability(app: FastAPI, service_name: str):

    @app.middleware("http")
    async def request_tracking(request: Request, call_next):

        request_id = (
            request.headers.get("X-Request-ID")
            or str(uuid.uuid4())
        )

        request.state.request_id = request_id

        start_time = time.perf_counter()

        try:
            response = await call_next(request)

            duration_ms = round(
                (time.perf_counter() - start_time) * 1000, 2
            )

            response.headers["X-Request-ID"] = request_id

            log_json({
                "event": "request_completed",
                "service": service_name,
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": duration_ms
            })

            return response

        except Exception:

            duration_ms = round(
                (time.perf_counter() - start_time) * 1000, 2
            )

            log_json({
                "event": "request_completed",
                "service": service_name,
                "request_id": request_id,
                "method": request.method,
                "path": request.url.path,
                "status_code": 500,
                "duration_ms": duration_ms
            })

            raise

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):

        request_id = getattr(
            request.state, "request_id", "unknown"
        )

        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": f"HTTP_{exc.status_code}",
                    "message": str(exc.detail)
                },
                "request_id": request_id
            },
            headers={"X-Request-ID": request_id}
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):

        request_id = getattr(
            request.state, "request_id", "unknown"
        )

        errors = [
            {
                "field": ".".join(str(x) for x in error["loc"]),
                "message": error["msg"]
            }
            for error in exc.errors()
        ]

        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Request validation failed",
                    "details": errors
                },
                "request_id": request_id
            },
            headers={"X-Request-ID": request_id}
        )

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, exc: Exception):

        request_id = getattr(
            request.state, "request_id", "unknown"
        )

        log_json({
            "event": "unexpected_error",
            "service": service_name,
            "request_id": request_id,
            "reason": str(exc)
        })

        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "An unexpected error occurred"
                },
                "request_id": request_id
            },
            headers={"X-Request-ID": request_id}
        )
