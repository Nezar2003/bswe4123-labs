# Lab 5 – A Safe Client for the Exams Office

## 1. Project Description

This project implements a command-line client for an Exams Office system.

The system contains three components:

- **CLI Client:** Allows users to list rooms, schedule exams, view bookings, and schedule multiple exams.
- **Exam Scheduler Service:** Validates exam requests, selects suitable rooms, and communicates with the Room Booking Service.
- **Room Booking Service:** Manages rooms and bookings and prevents overlapping reservations.

## 2. Project Files

- `exams.py` – Command-line client.
- `exam_scheduler_service.py` – Exam Scheduler service.
- `room_booking_service.py` – Room Booking service.
- `observability.py` – Logging and request ID utilities.
- `exams.csv` – CSV file containing 30 exam requests.

## 3. Requirements

- Python 3
- FastAPI
- Uvicorn
- HTTPX
- Pydantic

## 4. Running the Services

Open three PowerShell terminals in the project folder.

**Terminal 1 – Room Booking Service**

```powershell
uvicorn room_booking_service:app --port 8001
```

**Terminal 2 – Exam Scheduler Service**

```powershell
uvicorn exam_scheduler_service:app --port 8000
```

**Terminal 3 – CLI Client**

Run the client commands from the project folder.

## 5. CLI Commands

### 5.1 List Available Rooms

Displays the available rooms and their capacities.

```powershell
python exams.py rooms
```

### 5.2 Schedule an Exam

Schedules a new exam.

```powershell
python exams.py schedule --exam-id EXAM-2026-010 --course-code BSWE4123 --day 2026-12-20 --start-hour 10 --end-hour 12 --students 25
```

An idempotency key can also be provided:

```powershell
python exams.py schedule --exam-id EXAM-2026-011 --course-code BSWE4123 --day 2026-12-21 --start-hour 10 --end-hour 12 --students 25 --idempotency-key test-011
```

### 5.3 Show an Exam

Retrieves the booking information for an exam.

```powershell
python exams.py show --exam-id EXAM-2026-011
```

### 5.4 Schedule Multiple Exams

Reads exam requests from a CSV file and submits them as a batch.

```powershell
python exams.py schedule-batch --file exams.csv
```

The client generates a stable idempotency key for each exam using its exam ID.

## 6. Validation and Error Handling

The Exam Scheduler validates:

- Exam ID format: `EXAM-YYYY-NNN`.
- Course code format: 2–4 uppercase letters followed by 4 digits.
- Exam date must not be in the past.
- Start and end hours must be between 8 and 20.
- End hour must be after start hour.
- Student count must be between 1 and 500.

The Room Booking Service also validates booking dates, hours, and course codes.

Important HTTP responses include:

- **201:** New booking created.
- **200:** Existing identical booking returned.
- **404:** Room or booking not found.
- **409:** Booking conflict or no free suitable room.
- **422:** Invalid request or idempotency key conflict.
- **503:** Room Booking Service cannot be reached after retries.
- **504:** Room Booking Service timed out after retries.

## 7. Idempotency Implementation

The Exam Scheduler supports the `Idempotency-Key` header for POST `/exams` requests.

The service stores the request body and successful response in an in-memory dictionary.

It handles the following cases:

- **New key:** Processes the exam and saves the successful response.
- **Same key and same request body:** Returns the saved response with `Idempotency-Replayed: true`.
- **Same key and different request body:** Returns HTTP 422.
- **No key:** Processes the request without idempotency protection.

The CLI generates a key automatically for individual scheduling requests when one is not provided.

For batch requests, it uses `lab5-{exam_id}`. This keeps the same key when the batch is restarted.

**Note:** Idempotency records are stored in memory and are lost when the Exam Scheduler restarts.

## 8. Retry Mechanism

The CLI client retries requests when it encounters a timeout or connection error. It allows up to three additional attempts.

The Exam Scheduler also retries requests to the Room Booking Service when it receives an HTTP 5xx response, a timeout, or a connection error.

Both services use exponential backoff between retry attempts.

For POST `/exams`, the client reuses the same idempotency key during retries to avoid duplicate bookings.

## 9. Room Booking Features

The Room Booking Service provides two rooms:

| Room | Building | Capacity |
|---|---|---:|
| B205 | Engineering | 30 |
| A101 | Science | 20 |

The service prevents overlapping bookings for the same room and date.

It also supports:

- Creating and retrieving rooms.
- Creating and retrieving bookings.
- Deleting bookings.
- Returning HTTP 200 for an identical existing booking.
- Simulating temporary failures using `FAILURE_RATE`.
- Simulating service delays using `ROOMS_DELAY`.

## 10. Batch Test Results

A CSV file containing 30 exam requests was prepared.

The batch process was stopped manually before completion. It was then executed again using the same exam IDs and idempotency keys.

The results after resuming the interrupted batch were:

- New: 12
- Replayed: 15
- Rejected: 3
- Unknown: 0
- Total: 30

The three rejected requests received HTTP 409 because no free suitable room was available.

A subsequent full batch run produced:

- New: 0
- Replayed: 27
- Rejected: 3
- Unknown: 0
- Total: 30

The results show that previously successful requests were replayed instead of creating new bookings.

## 11. Performance Results

Performance was measured using p50 (median response time) and p95 (95th percentile response time).

| Component | p50 | p95 |
|---|---:|---:|
| CLI Client | 2376.64 ms | 6966.77 ms |
| Exam Scheduler | 3.05 ms | 5646.34 ms |
| Room Booking Service | 2.22 ms | 3.63 ms |

The CLI Client measures the total time from sending a request until receiving a response. Its timing includes communication with other services and retry delays.

The Exam Scheduler and Room Booking Service measure their own request processing times.

The Exam Scheduler measurements include successful and rejected requests, as well as retry attempts.

## 12. Lost Reply Recovery

During testing, the Exam Scheduler completed a request and saved its successful response.

When the same operation was submitted again using the same idempotency key, the Scheduler returned the saved response and logged an `idempotency_replay` event.

This demonstrates the replay behavior of the idempotency mechanism.

## 13. Logging and Observability

The system uses JSON logs to record important events.

The logs include information such as:

- Event name.
- Service name.
- Request ID.
- HTTP method and path.
- HTTP status code.
- Request duration.
- Retry attempts.
- Idempotency events.

Request IDs help track requests across the services.

## 14. Request Tracking and Error Handling

The `observability.py` module provides request tracking, JSON logging, and centralized error handling.

### Request IDs

Each request has a request ID.

The service uses the `X-Request-ID` header if it is provided. Otherwise, it generates a new UUID.

The request ID is returned in the response header and included in error responses.

### JSON Logging

The system records request information in JSON format, including:

- Event name.
- Service name.
- Request ID.
- HTTP method.
- Request path.
- HTTP status code.
- Request duration in milliseconds.

It also records unexpected errors and retry events.

### Error Handling

The module provides consistent error responses for:

- **Validation errors:** HTTP 422 with the `VALIDATION_ERROR` code and a list of validation problems.
- **HTTP errors:** Returns the appropriate HTTP status code with a structured error message.
- **Unexpected errors:** HTTP 500 with the `INTERNAL_ERROR` code.

This makes errors easier to understand and helps trace requests across the services.

## 15. Conclusion

This project demonstrates how a CLI client communicates with multiple services to schedule exams safely.

It implements validation, retries, idempotency, room availability checks, JSON logging, request tracking, and performance measurements.

The batch tests demonstrate how idempotency helps prevent duplicate bookings when interrupted operations are submitted again.