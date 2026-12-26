# -*- coding: utf-8 -*-
"""Version 1 input contract. VALIDATED means rule checks, not ground truth."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

Text = Annotated[str, Field(min_length=1)]


class JobStatus(StrEnum):
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    RETRYABLE_ERROR = "RETRYABLE_ERROR"
    RATE_LIMITED = "RATE_LIMITED"
    AUTH_REQUIRED = "AUTH_REQUIRED"
    ACCESS_BLOCKED = "ACCESS_BLOCKED"
    PARSE_ERROR = "PARSE_ERROR"
    NO_SERVICE = "NO_SERVICE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)

    @model_validator(mode="after")
    def timestamps(self):
        for value in self.__dict__.values():
            if isinstance(value, datetime) and value.utcoffset() != timedelta(hours=8):
                raise ValueError("All timestamps must explicitly use UTC+08:00 in schema v1")
        return self


class Station(Record):
    station_id: Text
    station_name: Text
    station_code: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    longitude: Annotated[float, Field(ge=-180, le=180)] | None = None
    latitude: Annotated[float, Field(ge=-90, le=90)] | None = None
    city_name: Text | None = None
    city_adcode: Annotated[str, Field(pattern=r"^\d{6}$")] | None = None
    province: Text | None = None
    mapping_source: Text | None = None
    mapping_confidence: Annotated[float, Field(ge=0, le=1)] | None = None
    mapping_version: Text | None = None

    @model_validator(mode="after")
    def mapping(self):
        if (self.longitude is None) != (self.latitude is None):
            raise ValueError("Coordinates must be both supplied or both NULL")
        if self.city_adcode and not all((self.city_name, self.mapping_source, self.mapping_version)):
            raise ValueError("Administrative mapping needs name, source and boundary version")
        return self


class Service(Record):
    service_id: Text
    train_no: Text
    display_code: Annotated[str, Field(pattern=r"^[A-Z]?\d{1,5}(/[A-Z]?\d{1,5})*$")]
    train_type: Literal["G", "D", "C", "Z", "T", "K", "S", "Y", "L", "P", "OTHER"]
    origin_station: Text
    destination_station: Text
    service_date: date
    collected_at: datetime
    source_id: Text
    source_version: Text
    validation_status: Literal["VALIDATED"] = "VALIDATED"

    @model_validator(mode="after")
    def classification(self):
        first = self.display_code[0]
        expected = first if first in "GDCZTK SYL".replace(" ", "") else ("P" if first.isdigit() else "OTHER")
        if expected != self.train_type:
            raise ValueError("train_type inconsistent with display_code")
        return self


class Stop(Record):
    service_id: Text
    stop_sequence: Annotated[str, Field(pattern=r"^\d+$")]
    station_id: Text
    arrival_datetime: datetime | None = None
    departure_datetime: datetime | None = None
    arrival_day_offset: Annotated[int, Field(ge=0, strict=True)] | None = None
    departure_day_offset: Annotated[int, Field(ge=0, strict=True)] | None = None
    source_id: Text


class Price(Record):
    price_id: Text
    service_id: Text
    travel_date: date
    origin_station_id: Text
    destination_station_id: Text
    seat_class: Literal["BUSINESS", "FIRST", "SECOND", "PREMIUM", "SOFT_SLEEPER", "HARD_SLEEPER", "SOFT_SEAT", "HARD_SEAT", "STANDING", "OTHER"]
    fare_type: Literal["PUBLISHED", "EXECUTED"]
    price: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)] | None = None
    currency: Literal["CNY"] = "CNY"
    collected_at: datetime
    source_id: Text
    validation_status: Literal["UNVERIFIED"] = "UNVERIFIED"


class Bundle(Record):
    stations: list[Station] = Field(default_factory=list)
    train_services: list[Service] = Field(default_factory=list)
    train_stops: list[Stop] = Field(default_factory=list)
    ticket_prices: list[Price] = Field(default_factory=list)

    @model_validator(mode="after")
    def relationships(self):
        def index(rows, key):
            result = {}
            for row in rows:
                ident = key(row)
                if ident in result:
                    raise ValueError(f"Duplicate key: {ident}")
                result[ident] = row
            return result

        stations = index(self.stations, lambda r: r.station_id)
        services = index(self.train_services, lambda r: r.service_id)
        index(self.train_services, lambda r: (r.source_id, r.source_version, r.train_no, r.service_date))
        index(self.ticket_prices, lambda r: r.price_id)
        index(self.train_stops, lambda r: (r.service_id, int(r.stop_sequence)))
        by_service = {key: [] for key in services}
        for stop in self.train_stops:
            if stop.service_id not in services or stop.station_id not in stations:
                raise ValueError("Stop refers to unknown service/station")
            if int(stop.stop_sequence) < 1:
                raise ValueError("Stop sequence must be positive")
            service = services[stop.service_id]
            if stop.source_id != service.source_id:
                raise ValueError("Stop source differs from service source")
            for prefix in ("arrival", "departure"):
                timestamp = getattr(stop, prefix + "_datetime")
                offset = getattr(stop, prefix + "_day_offset")
                if timestamp is not None and (offset is None or (timestamp.date() - service.service_date).days != offset):
                    raise ValueError("Datetime and explicit day offset disagree")
            by_service[stop.service_id].append(stop)
        for service in services.values():
            if service.origin_station not in stations or service.destination_station not in stations:
                raise ValueError("Unknown service endpoint")
            stops = sorted(by_service[service.service_id], key=lambda r: int(r.stop_sequence))
            if len(stops) < 2:
                raise ValueError("Service must provide at least two stops")
            if stops[0].station_id != service.origin_station or stops[-1].station_id != service.destination_station:
                raise ValueError("Service endpoints disagree with stop sequence")
            previous = None
            for stop in stops:
                for timestamp in (stop.arrival_datetime, stop.departure_datetime):
                    if timestamp is not None:
                        if previous is not None and timestamp < previous:
                            raise ValueError("Timetable goes backwards")
                        previous = timestamp
        for price in self.ticket_prices:
            if price.service_id not in services:
                raise ValueError("Price refers to unknown service")
            service = services[price.service_id]
            if price.source_id != service.source_id:
                raise ValueError("Price source differs from service source")
            stops = by_service[price.service_id]
            pairs = [(a, b) for a in stops for b in stops
                     if a.station_id == price.origin_station_id and b.station_id == price.destination_station_id
                     and int(a.stop_sequence) < int(b.stop_sequence)]
            if len(pairs) != 1:
                raise ValueError("Price OD absent, reversed or ambiguous in stop sequence")
            departure = pairs[0][0].departure_datetime
            if departure is None or price.travel_date != departure.date():
                raise ValueError("Price travel date requires matching known boarding departure date")
        return self
