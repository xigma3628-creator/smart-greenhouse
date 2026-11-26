"""Local-date daily aggregation persisted in the daily table."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .db import TS_FORMAT


def _round_half_up(value, places=0):
    if value is None:
        return 0
    quantum = Decimal("1") if places == 0 else Decimal("1").scaleb(-places)
    result = Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP)
    return int(result) if places == 0 else float(result)


class ReportService:
    def __init__(self, db):
        self.db = db

    def daily(self, days=7):
        try:
            days = int(days)
        except (TypeError, ValueError) as exc:
            raise ValueError("days must be an integer") from exc
        if not 1 <= days <= 31:
            raise ValueError("days must be between 1 and 31")

        today = date.today()
        first = today - timedelta(days=days - 1)
        dates = [(first + timedelta(days=offset)).isoformat() for offset in range(days)]
        telemetry = self.db.daily_telemetry_aggregates(dates[0], dates[-1])
        states = self.db.state_rows_between(
            dates[0], dates[-1], devices=("lights", "fert")
        )
        alarm_counts = self.db.alarm_counts_between(dates[0], dates[-1])

        aggregates = {
            day: {
                "tmax": None, "tmin": None, "hum_sum": 0.0, "hum_count": 0,
                "light_seconds": 0.0, "irrig": 0,
            }
            for day in dates
        }
        for row in telemetry:
            day = str(row.get("date", ""))
            if day not in aggregates:
                continue
            values = aggregates[day]
            if row.get("tmax") is not None:
                values["tmax"] = float(row["tmax"])
            if row.get("tmin") is not None:
                values["tmin"] = float(row["tmin"])
            values["hum_sum"] += float(row.get("hum_sum") or 0)
            values["hum_count"] += int(row.get("hum_count") or 0)

        range_start = datetime.combine(first, time.min)
        range_end = datetime.combine(today + timedelta(days=1), time.min)
        now = datetime.now()
        for device in ("lights", "fert"):
            previous = self.db.device_state_before(
                range_start.strftime(TS_FORMAT), device
            )
            previous_on = bool(previous and previous.get("on"))
            open_since = range_start if previous_on else None
            for row in states:
                if row.get("device") != device:
                    continue
                try:
                    stamp = datetime.strptime(row["ts"], TS_FORMAT)
                except (KeyError, TypeError, ValueError):
                    continue
                if stamp < range_start or stamp >= range_end:
                    continue
                current_on = bool(row.get("on"))
                if device == "fert":
                    if current_on and not previous_on:
                        aggregates[stamp.date().isoformat()]["irrig"] += 1
                elif current_on and not previous_on:
                    open_since = stamp
                elif not current_on and previous_on:
                    self._add_light_interval(aggregates, open_since, stamp, range_end, now)
                    open_since = None
                previous_on = current_on
            if device == "lights" and previous_on:
                self._add_light_interval(
                    aggregates, open_since, min(range_end, now), range_end, now
                )

        output = []
        daily_rows = []
        for day in dates:
            values = aggregates[day]
            light_min = int(_round_half_up(values["light_seconds"] / 60.0, 0))
            tmax = _round_half_up(values["tmax"], 1) if values["tmax"] is not None else 0.0
            tmin = _round_half_up(values["tmin"], 1) if values["tmin"] is not None else 0.0
            hum_avg = _round_half_up(values["hum_sum"] / values["hum_count"], 0) if values["hum_count"] else 0
            alarms = int(alarm_counts.get(day, 0))
            daily_rows.append(
                {
                    "date": day,
                    "tmax": tmax,
                    "tmin": tmin,
                    "humAvg": hum_avg,
                    "light_min": light_min,
                    "irrig": values["irrig"],
                    "alarms": alarms,
                }
            )
            output.append(
                {
                    "date": day,
                    "tmax": tmax,
                    "tmin": tmin,
                    "humAvg": hum_avg,
                    "lightH": _round_half_up(light_min / 60.0, 1),
                    "irrig": values["irrig"],
                    "alarms": alarms,
                }
            )

        # Includes zero-filled dates, making the report durable across restarts.
        self.db.upsert_daily(daily_rows)
        return output

    @staticmethod
    def _add_light_interval(aggregates, start, end, range_end, now):
        if start is None or end is None or end <= start:
            return
        end = min(end, range_end, now)
        cursor = start
        while cursor < end:
            next_midnight = datetime.combine(cursor.date() + timedelta(days=1), time.min)
            segment_end = min(end, next_midnight)
            day = cursor.date().isoformat()
            if day in aggregates:
                aggregates[day]["light_seconds"] += (
                    segment_end - cursor
                ).total_seconds()
            cursor = segment_end
