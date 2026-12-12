
import os
import time
import re
import json
import threading
import httpx

from datetime import date
from fastapi import FastAPI, HTTPException, Request, Header, Response
from pydantic import (
    BaseModel,
    Field,
    field_validator,
    ValidationInfo
)

from observability import setup_observability, log_json


app = FastAPI(title="Exam Scheduler Service")

setup_observability(app, "exam_scheduler_service")


ROOMS_URL = os.getenv("ROOMS_URL", "http://localhost:8001")
TIMEOUT = float(os.getenv("ROOMS_TIMEOUT", "2.0"))
MAX_RETRIES = int(os.getenv("MAX_RETRIES", "3"))


# Idempotency storage
idempotency_records = {}
idempotency_lock = threading.RLock()


class ExamRequest(BaseModel):
    exam_id: str
    course_code: str
    day: date
    start_hour: int = Field(ge=8, le=20)
    end_hour: int = Field(ge=8, le=20)
    students: int = Field(ge=1, le=500)

    @field_validator("exam_id")
    @classmethod
    def validate_exam_id(cls, value):
        if not re.fullmatch(r"EXAM-\d{4}-\d{3}", value):
            raise ValueError(
                "Exam ID must follow EXAM-YYYY-NNN"
            )
        return value

    @field_validator("course_code")
    @classmethod
    def validate_course_code(cls, value):
        if not re.fullmatch(r"[A-Z]{2,4}\d{4}", value):
            raise ValueError("Invalid course code format")
        return value

    @field_validator("day")
    @classmethod
    def validate_day(cls, value):
        if value < date.today():
            raise ValueError("Exam date cannot be in the past")
        return value

    @field_validator("end_hour")
    @classmethod
    def check_hours(cls, value, info: ValidationInfo):
        start = info.data.get("start_hour")

        if start is not None and value <= start:
            raise ValueError(
                "End hour must be after start hour"
            )

        return value


def request_with_retry(method, url, request_id, **kwargs):

    headers = dict(kwargs.pop("headers", {}))
    headers["X-Request-ID"] = request_id

    for attempt in range(1, MAX_RETRIES + 2):

        try:
            response = httpx.request(
                method,
                url,
                timeout=TIMEOUT,
                headers=headers,
                **kwargs
            )

            if response.status_code >= 500:

                reason = f"HTTP {response.status_code}"

                if attempt <= MAX_RETRIES:

                    log_json({
                        "event": "retry",
                        "service": "exam_scheduler_service",
                        "request_id": request_id,
                        "attempt": attempt,
                        "reason": reason
                    })

                    time.sleep(0.5 * (2 ** (attempt - 1)))
                    continue

                raise HTTPException(
                    status_code=502,
                    detail="Room Booking Service returned an error"
                )

            return response

        except httpx.TimeoutException:

            if attempt <= MAX_RETRIES:

                log_json({
                    "event": "retry",
                    "service": "exam_scheduler_service",
                    "request_id": request_id,
                    "attempt": attempt,
                    "reason": "Timeout"
                })

                time.sleep(0.5 * (2 ** (attempt - 1)))

            else:
                raise HTTPException(
                    status_code=504,
                    detail="Room Booking Service timed out"
                )

        except httpx.ConnectError:

            if attempt <= MAX_RETRIES:

                log_json({
                    "event": "retry",
                    "service": "exam_scheduler_service",
                    "request_id": request_id,
                    "attempt": attempt,
                    "reason": "Connection error"
                })

                time.sleep(0.5 * (2 ** (attempt - 1)))

            else:
                raise HTTPException(
                    status_code=503,
                    detail="Room Booking Service cannot be reached"
                )


@app.get("/config")
def get_config():
    return {
        "rooms_url": ROOMS_URL,
        "timeout": TIMEOUT,
        "max_retries": MAX_RETRIES
    }


def get_rooms(request_id):

    response = request_with_retry(
        "GET",
        f"{ROOMS_URL}/rooms",
        request_id
    )

    if response.status_code != 200:
        raise HTTPException(
            status_code=502,
            detail="Could not retrieve rooms"
        )

    return response.json()


def find_suitable_rooms(students, request_id):

    rooms = get_rooms(request_id)

    return [
        room for room in rooms
        if room["capacity"] >= students
    ]


def perform_booking(exam, request_id):

    suitable_rooms = find_suitable_rooms(
        exam.students,
        request_id
    )

    if not suitable_rooms:
        raise HTTPException(
            status_code=409,
            detail="No suitable room available"
        )

    for room in suitable_rooms:

        booking_data = {
            "room_id": room["id"],
            "date": exam.day.isoformat(),
            "start_hour": exam.start_hour,
            "end_hour": exam.end_hour,
            "purpose": exam.course_code
        }

        response = request_with_retry(
            "PUT",
            f"{ROOMS_URL}/bookings/{exam.exam_id}-{room['id']}",
            request_id,
            json=booking_data
        )

        if response.status_code in (200, 201):

            return {
                "message": "Exam scheduled successfully",
                "request_id": request_id,
                "exam_id": exam.exam_id,
                "room": room,
                "booking": response.json()
            }

        if response.status_code in (409, 404):
            continue

        raise HTTPException(
            status_code=502,
            detail="Room Booking Service returned an unexpected response"
        )

    raise HTTPException(
        status_code=409,
        detail="No free suitable room available"
    )


@app.post("/exams", status_code=201)
def schedule_exam(
    exam: ExamRequest,
    request: Request,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key"
    )
):

    request_id = request.state.request_id

    # Requests without an idempotency key
    # are processed normally without automatic deduplication.

    if idempotency_key is None:

        result = perform_booking(exam, request_id)

        return result

    if not idempotency_key.strip():
        raise HTTPException(
            status_code=422,
            detail="Idempotency-Key cannot be empty"
        )

    # Create a consistent representation of the request body.

    request_body = json.dumps(
        exam.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":")
    )

    # Protect the lookup and booking operation
    # against concurrent requests using the same key.

    with idempotency_lock:

        existing = idempotency_records.get(idempotency_key)

        if existing is not None:

            # Same key, different body

            if existing["request_body"] != request_body:

                log_json({
                    "event": "idempotency_conflict",
                    "service": "exam_scheduler_service",
                    "request_id": request_id,
                    "exam_id": exam.exam_id
                })

                raise HTTPException(
                    status_code=422,
                    detail="Idempotency-Key was already used with a different request body"
                )

            # Same key, same body: return saved result

            log_json({
                "event": "idempotency_replay",
                "service": "exam_scheduler_service",
                "request_id": request_id,
                "exam_id": exam.exam_id
            })

            response.headers["Idempotency-Replayed"] = "true"

            return existing["result"]

        # New operation

        result = perform_booking(exam, request_id)

        # Save successful result before returning it.

        idempotency_records[idempotency_key] = {
            "request_body": request_body,
            "result": result
        }

        log_json({
            "event": "idempotency_new",
            "service": "exam_scheduler_service",
            "request_id": request_id,
            "exam_id": exam.exam_id
        })

        response.headers["Idempotency-Replayed"] = "false"

        return result
