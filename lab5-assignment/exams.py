
import argparse
import csv
import json
import logging
import statistics
import time
import uuid

import httpx


SCHEDULER_URL = "http://localhost:8000"
ROOMS_URL = "http://localhost:8001"

MAX_RETRIES = 3
TIMEOUT = 5.0

logging.basicConfig(
    level=logging.INFO,
    format="%(message)s"
)

logger = logging.getLogger("exams_client")


def log_json(data):
    logger.info(json.dumps(data, default=str))


def percentile(values, percent):
    if not values:
        return 0

    ordered = sorted(values)

    if len(ordered) == 1:
        return ordered[0]

    position = (len(ordered) - 1) * percent / 100

    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)

    weight = position - lower

    return (
        ordered[lower] * (1 - weight)
        + ordered[upper] * weight
    )


def send_request(method, url, request_id, **kwargs):

    headers = dict(kwargs.pop("headers", {}))
    headers["X-Request-ID"] = request_id

    start_time = time.perf_counter()

    try:
        response = httpx.request(
            method,
            url,
            headers=headers,
            timeout=TIMEOUT,
            **kwargs
        )

        return response

    finally:
        duration_ms = round(
            (time.perf_counter() - start_time) * 1000,
            2
        )

        log_json({
            "event": "request_completed",
            "service": "exams_client",
            "request_id": request_id,
            "method": method,
            "path": url,
            "duration_ms": duration_ms
        })


def request_with_retry(
    method,
    url,
    request_id,
    idempotency_key=None,
    **kwargs
):

    if method.upper() == "POST" and not idempotency_key:
        raise ValueError(
            "POST retries require an Idempotency-Key"
        )

    headers = dict(kwargs.pop("headers", {}))

    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key

    for attempt in range(MAX_RETRIES + 1):

        try:

            response = send_request(
                method,
                url,
                request_id,
                headers=headers,
                **kwargs
            )

            return response

        except (httpx.TimeoutException, httpx.ConnectError) as exc:

            if attempt >= MAX_RETRIES:
                print("Result: unknown")
                print(
                    "Reason: No reliable response received "
                    "after retries."
                )

                log_json({
                    "event": "request_unknown",
                    "service": "exams_client",
                    "request_id": request_id,
                    "reason": type(exc).__name__
                })

                return None

            log_json({
                "event": "retry",
                "service": "exams_client",
                "request_id": request_id,
                "attempt": attempt + 1,
                "reason": type(exc).__name__
            })

            time.sleep(0.5 * (2 ** attempt))

    return None


def print_validation_errors(response):

    try:
        data = response.json()
    except ValueError:
        print("Invalid response from server.")
        return

    error = data.get("error", {})

    if error.get("code") == "VALIDATION_ERROR":

        print("Validation errors:")

        for item in error.get("details", []):
            print(
                f"- {item.get('field')}: "
                f"{item.get('message')}"
            )

    else:
        print("Error:", error.get("message", data))


def print_result(response, request_id):

    if response is None:
        return

    print("Request ID:", request_id)
    print("HTTP Status:", response.status_code)

    if response.status_code in (200, 201):

        print("Result: successful")

        replayed = (
            response.headers.get(
                "Idempotency-Replayed", "false"
            ).lower() == "true"
        )

        print(
            "Booking type:",
            "replayed" if replayed else "new"
        )

        print(json.dumps(
            response.json(),
            indent=2
        ))

    elif response.status_code == 422:

        print("Result: rejected")
        print_validation_errors(response)

    else:

        print("Result: rejected")

        try:
            print(response.json())
        except ValueError:
            print(response.text)


def build_exam(args):

    return {
        "exam_id": args.exam_id,
        "course_code": args.course_code,
        "day": args.day,
        "start_hour": args.start_hour,
        "end_hour": args.end_hour,
        "students": args.students
    }


def command_rooms(args):

    request_id = str(uuid.uuid4())

    response = request_with_retry(
        "GET",
        f"{args.rooms_url}/rooms",
        request_id
    )

    if response is None:
        return

    if response.status_code == 200:

        print("Available rooms:")

        for room in response.json():

            print(
                f"{room['id']} | "
                f"{room['building']} | "
                f"Capacity: {room['capacity']}"
            )

    else:
        print_result(response, request_id)


def command_schedule(args):

    request_id = str(uuid.uuid4())

    idempotency_key = (
        args.idempotency_key or str(uuid.uuid4())
    )

    exam = build_exam(args)

    print("Scheduling exam:", exam["exam_id"])

    response = request_with_retry(
        "POST",
        f"{args.scheduler_url}/exams",
        request_id,
        idempotency_key=idempotency_key,
        json=exam
    )

    print_result(response, request_id)


def command_show(args):

    request_id = str(uuid.uuid4())

    rooms_response = request_with_retry(
        "GET",
        f"{args.rooms_url}/rooms",
        request_id
    )

    if rooms_response is None:
        return

    if rooms_response.status_code != 200:
        print_result(rooms_response, request_id)
        return

    for room in rooms_response.json():

        booking_id = f"{args.exam_id}-{room['id']}"

        response = request_with_retry(
            "GET",
            f"{args.rooms_url}/bookings/{booking_id}",
            request_id
        )

        if response is None:
            return

        if response.status_code == 200:

            print("Booking found:")
            print("Request ID:", request_id)

            print(json.dumps(
                response.json(),
                indent=2
            ))

            return

        if response.status_code != 404:

            print_result(response, request_id)
            return

    print("Booking not found for:", args.exam_id)
    print("Request ID:", request_id)


def command_batch(args):

    new_count = 0
    replayed_count = 0
    rejected_count = 0
    unknown_count = 0

    durations = []

    try:
        with open(
            args.file,
            mode="r",
            encoding="utf-8-sig",
            newline=""
        ) as csv_file:

            reader = csv.DictReader(csv_file)

            required_columns = {
                "exam_id",
                "course_code",
                "day",
                "start_hour",
                "end_hour",
                "students"
            }

            if not reader.fieldnames or not required_columns.issubset(
                set(reader.fieldnames)
            ):
                print("CSV file has missing columns.")
                print("Required:", ", ".join(sorted(required_columns)))
                return

            for row in reader:

                exam_id = row["exam_id"].strip()

                request_id = str(uuid.uuid4())

                # Stable key: the same exam always gets
                # the same key when the batch is rerun.

                idempotency_key = f"lab5-{exam_id}"

                exam = {
                    "exam_id": exam_id,
                    "course_code": row["course_code"].strip(),
                    "day": row["day"].strip(),
                    "start_hour": int(row["start_hour"]),
                    "end_hour": int(row["end_hour"]),
                    "students": int(row["students"])
                }

                print("\nScheduling:", exam_id)

                start = time.perf_counter()

                response = request_with_retry(
                    "POST",
                    f"{args.scheduler_url}/exams",
                    request_id,
                    idempotency_key=idempotency_key,
                    json=exam
                )

                duration = (
                    time.perf_counter() - start
                ) * 1000

                durations.append(duration)

                if response is None:

                    unknown_count += 1
                    continue

                print_result(response, request_id)

                if response.status_code in (200, 201):

                    replayed = (
                        response.headers.get(
                            "Idempotency-Replayed", "false"
                        ).lower() == "true"
                    )

                    if replayed:
                        replayed_count += 1
                    else:
                        new_count += 1

                else:
                    rejected_count += 1

    except FileNotFoundError:

        print("CSV file not found:", args.file)
        return

    except (ValueError, KeyError) as exc:

        print("CSV data error:", str(exc))
        return

    print("\n========== BATCH SUMMARY ==========")

    print("New:", new_count)
    print("Replayed:", replayed_count)
    print("Rejected:", rejected_count)
    print("Unknown:", unknown_count)

    print("Total:", len(durations))

    print("\nClient Performance:")

    print(
        "p50:",
        round(percentile(durations, 50), 2),
        "ms"
    )

    print(
        "p95:",
        round(percentile(durations, 95), 2),
        "ms"
    )


def create_parser():

    parser = argparse.ArgumentParser(
        description="Safe Exams Office Client"
    )

    parser.add_argument(
        "--scheduler-url",
        default=SCHEDULER_URL
    )

    parser.add_argument(
        "--rooms-url",
        default=ROOMS_URL
    )

    subparsers = parser.add_subparsers(
        dest="command",
        required=True
    )

    # Rooms command

    rooms_parser = subparsers.add_parser("rooms")
    rooms_parser.set_defaults(func=command_rooms)

    # Schedule command

    schedule_parser = subparsers.add_parser("schedule")

    schedule_parser.add_argument("--exam-id", required=True)
    schedule_parser.add_argument("--course-code", required=True)
    schedule_parser.add_argument("--day", required=True)
    schedule_parser.add_argument("--start-hour", type=int, required=True)
    schedule_parser.add_argument("--end-hour", type=int, required=True)
    schedule_parser.add_argument("--students", type=int, required=True)
    schedule_parser.add_argument("--idempotency-key")

    schedule_parser.set_defaults(func=command_schedule)

    # Show command

    show_parser = subparsers.add_parser("show")
    show_parser.add_argument("--exam-id", required=True)
    show_parser.set_defaults(func=command_show)

    # Batch command

    batch_parser = subparsers.add_parser("schedule-batch")
    batch_parser.add_argument("--file", required=True)
    batch_parser.set_defaults(func=command_batch)

    return parser


def main():

    parser = create_parser()

    args = parser.parse_args()

    args.func(args)


if __name__ == "__main__":
    main()
