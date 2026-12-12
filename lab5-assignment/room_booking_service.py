
import re
import asyncio
import os
import random
import threading

from datetime import date
from observability import setup_observability
from fastapi import FastAPI, HTTPException, Path, Response, Request
from pydantic import BaseModel, Field, model_validator, field_validator


app = FastAPI(title="Room Booking Service")

DELAY = float(os.getenv("ROOMS_DELAY", "0"))
FAILURE_RATE = float(os.getenv("FAILURE_RATE", "0.3"))

setup_observability(app, "room_booking_service")

# Protect shared booking data from concurrent updates.
booking_lock = threading.RLock()


@app.middleware("http")
async def slow_down(request: Request, call_next):
    if DELAY > 0:
        await asyncio.sleep(DELAY)

    return await call_next(request)


class Room(BaseModel):
    id: str
    building: str
    capacity: int = Field(ge=1)


class Booking(BaseModel):
    room_id: str
    date: date
    start_hour: int = Field(ge=8, le=20)
    end_hour: int = Field(ge=8, le=20)
    purpose: str

    @field_validator("purpose")
    @classmethod
    def validate_course_code(cls, value):
        if not re.fullmatch(r"[A-Z]{2,4}\d{4}", value):
            raise ValueError("Invalid course code format")

        return value

    @field_validator("date")
    @classmethod
    def check_date(cls, value):
        if value < date.today():
            raise ValueError("Exam date cannot be in the past")

        return value

    @model_validator(mode="after")
    def check_hours(self):
        if self.end_hour <= self.start_hour:
            raise ValueError("End hour must be after start hour")

        return self


# Available rooms
rooms = {
    "B205": {
        "id": "B205",
        "building": "Engineering",
        "capacity": 30
    },
    "A101": {
        "id": "A101",
        "building": "Science",
        "capacity": 20
    }
}


# Stored bookings
bookings = {}


@app.get("/rooms")
def get_rooms():
    return list(rooms.values())


@app.post("/rooms", status_code=201)
def create_room(room: Room):

    with booking_lock:

        if room.id in rooms:
            raise HTTPException(
                status_code=409,
                detail="Room already exists"
            )

        rooms[room.id] = room.model_dump()

        return rooms[room.id]


@app.get("/rooms/{room_id}")
def get_room(room_id: str):

    if room_id not in rooms:
        raise HTTPException(
            status_code=404,
            detail="Room not found"
        )

    return rooms[room_id]


@app.put("/bookings/{booking_id}")
def create_booking(
    booking: Booking,
    response: Response,
    booking_id: str = Path(
        ...,
        pattern=r"^EXAM-\d{4}-\d{3}-[A-Z]\d{3}$"
    )
):

    # Simulate temporary service failures.
    if random.random() < FAILURE_RATE:

        raise HTTPException(
            status_code=503,
            detail="Simulated temporary Room Booking failure"
        )

    new_booking = booking.model_dump(mode="json")

    with booking_lock:

        # Check whether this booking already exists.
        if booking_id in bookings:

            if bookings[booking_id] == new_booking:

                response.status_code = 200

                return bookings[booking_id]

            raise HTTPException(
                status_code=409,
                detail="Booking ID already exists with different data"
            )

        # Check whether the requested room exists.
        if booking.room_id not in rooms:

            raise HTTPException(
                status_code=404,
                detail="Room not found"
            )

        # Check for overlapping bookings.
        for old_booking in bookings.values():

            if (
                old_booking["room_id"] == booking.room_id
                and old_booking["date"] == str(booking.date)
                and booking.start_hour < old_booking["end_hour"]
                and booking.end_hour > old_booking["start_hour"]
            ):

                raise HTTPException(
                    status_code=409,
                    detail="Booking conflict"
                )

        # Create a new booking.
        bookings[booking_id] = new_booking

        response.status_code = 201

        return bookings[booking_id]


@app.get("/bookings")
def get_bookings():
    return list(bookings.values())


@app.get("/bookings/{booking_id}")
def get_booking(booking_id: str):

    if booking_id not in bookings:

        raise HTTPException(
            status_code=404,
            detail="Booking not found"
        )

    return bookings[booking_id]


@app.delete("/bookings/{booking_id}", status_code=204)
def delete_booking(booking_id: str):

    with booking_lock:

        if booking_id not in bookings:

            raise HTTPException(
                status_code=404,
                detail="Booking not found"
            )

        del bookings[booking_id]

    return Response(status_code=204)
