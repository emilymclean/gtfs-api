import base64
import hashlib
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Dict, Optional, Set, Tuple
from zoneinfo import ZoneInfo

import click
import pandas as pd

SYDNEY_TZ = ZoneInfo("Australia/Sydney")
WEEKDAY_COLUMNS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
END_DATE_GRACE_DAYS = 1
START_DATE_LOOKAHEAD_DAYS = 14


def parse_gtfs_date(value) -> date:
    return datetime.strptime(str(value).strip(), "%Y%m%d").date()


def get_current_sydney_date(current_date: Optional[date] = None) -> date:
    if current_date is None:
        return datetime.now(SYDNEY_TZ).date()
    return current_date


def get_active_date_bounds(current_date: Optional[date] = None) -> Tuple[date, date]:
    today = get_current_sydney_date(current_date)
    return (
        today - timedelta(days=END_DATE_GRACE_DAYS),
        today + timedelta(days=START_DATE_LOOKAHEAD_DAYS),
    )


def has_active_date_on_or_after(
    start_date: date,
    end_date: date,
    active_weekdays: Tuple[bool, ...],
    min_date: date,
    added_dates: Set[date],
    removed_dates: Set[date],
) -> bool:
    if any(d >= min_date for d in added_dates):
        return True

    if end_date < min_date or start_date > end_date or not any(active_weekdays):
        return False

    day = max(start_date, min_date)
    while day <= end_date:
        if active_weekdays[day.weekday()] and day not in removed_dates:
            return True
        day += timedelta(days=1)

    return False


def has_active_date_on_or_before(
    start_date: date,
    end_date: date,
    active_weekdays: Tuple[bool, ...],
    max_date: date,
    added_dates: Set[date],
    removed_dates: Set[date],
) -> bool:
    if any(d <= max_date for d in added_dates):
        return True

    if start_date > max_date or start_date > end_date or not any(active_weekdays):
        return False

    day = start_date
    upper = min(end_date, max_date)
    while day <= upper:
        if active_weekdays[day.weekday()] and day not in removed_dates:
            return True
        day += timedelta(days=1)

    return False


def service_should_be_kept(
    row: pd.Series,
    min_end_date: date,
    max_start_date: date,
    added_dates: Set[date],
    removed_dates: Set[date],
) -> bool:
    start_date = parse_gtfs_date(row["start_date"])
    end_date = parse_gtfs_date(row["end_date"])
    active_weekdays = tuple(int(row[col]) == 1 for col in WEEKDAY_COLUMNS)

    return (
        has_active_date_on_or_after(
            start_date, end_date, active_weekdays, min_end_date, added_dates, removed_dates
        )
        and has_active_date_on_or_before(
            start_date, end_date, active_weekdays, max_start_date, added_dates, removed_dates
        )
    )


def cull_services_and_trips(
    calendar_csv: pd.DataFrame,
    calendar_date_csv: pd.DataFrame,
    trips_csv: pd.DataFrame,
    stop_time_csv: pd.DataFrame,
    current_date: Optional[date] = None,
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    min_end_date, max_start_date = get_active_date_bounds(current_date)

    added_dates_by_service: Dict[str, Set[date]] = {}
    removed_dates_by_service: Dict[str, Set[date]] = {}
    for _, row in calendar_date_csv.iterrows():
        service_id = f"{row['service_id']}"
        exception_date = parse_gtfs_date(row["date"])
        exception_type = int(row["exception_type"])
        if exception_type == 1:
            added_dates_by_service.setdefault(service_id, set()).add(exception_date)
        elif exception_type == 2:
            removed_dates_by_service.setdefault(service_id, set()).add(exception_date)

    keep_calendar_mask = pd.Series(
        [
            service_should_be_kept(
                row,
                min_end_date,
                max_start_date,
                added_dates_by_service.get(f"{row['service_id']}", set()),
                removed_dates_by_service.get(f"{row['service_id']}", set()),
            )
            for _, row in calendar_csv.iterrows()
        ],
        index=calendar_csv.index,
        dtype=bool,
    )

    calendar_csv = calendar_csv[keep_calendar_mask].copy()
    active_service_ids = set(calendar_csv["service_id"].astype(str))

    calendar_date_csv = calendar_date_csv[
        calendar_date_csv["service_id"].astype(str).isin(active_service_ids)
    ].copy()
    trips_csv = trips_csv[
        trips_csv["service_id"].astype(str).isin(active_service_ids)
    ].copy()

    active_trip_ids = set(trips_csv["trip_id"].astype(str))
    stop_time_csv = stop_time_csv[
        stop_time_csv["trip_id"].astype(str).isin(active_trip_ids)
    ].copy()

    return calendar_csv, calendar_date_csv, trips_csv, stop_time_csv


def map_route_id(route_id: str) -> str:
    r = route_id.partition("_")[0]

    if r == "1":
        return "ACTO001"
    elif r == "X1" or r == "X2":
        return r
    else:
        return f"{r}-10657"


def map_route_name(route_name: str) -> str:
    return route_name.removeprefix("S - ")


def route_is_school_only(route_id: str) -> bool:
    try:
        return int(route_id.partition("_")[0]) >= 1000
    except ValueError:
        return False


def combine_routes(df: pd.DataFrame):
    return df.drop_duplicates(subset='route_id', keep='first')


service_id_map = {}


def generate_service_id_map(calendar_csv: pd.DataFrame):
    service_id_map.clear()
    for index, row in calendar_csv.iterrows():
        service_id_map[f"{row['service_id']}"] = (f"{row['service_id']}-" +
            base64.urlsafe_b64encode(
                hashlib.sha1((f"{row['monday']},{row['tuesday']},"
                              f"{row['wednesday']},{row['thursday']},{row['friday']},"
                              f"{row['saturday']},{row['sunday']},{row['start_date']},"
                              f"{row['end_date']}").encode("utf-8")).digest()
            ).decode("utf-8")[0:16])


def map_service_id(service_id: str) -> str:
    return service_id_map[f"{service_id}"]


def stop_is_school_only(stop_name: str) -> bool:
    return stop_name.endswith(" SSO")


@click.group()
def cli() -> None:
    pass


@click.command()
@click.option('--input-folder', '-i', required=True)
@click.option('--output-folder', '-o', required=True)
def process(
    input_folder: str,
    output_folder: str,
):
    stop_csv = pd.read_csv(Path(input_folder).joinpath("stops.txt"), keep_default_na=False)
    route_csv = pd.read_csv(Path(input_folder).joinpath("routes.txt"), keep_default_na=False)
    calendar_csv = pd.read_csv(Path(input_folder).joinpath("calendar.txt"), keep_default_na=False)
    calendar_date_csv = pd.read_csv(Path(input_folder).joinpath("calendar_dates.txt"), keep_default_na=False)
    shape_csv = pd.read_csv(Path(input_folder).joinpath("shapes.txt"), keep_default_na=False)
    stop_time_csv = pd.read_csv(Path(input_folder).joinpath("stop_times.txt"), keep_default_na=False)
    trips_csv = pd.read_csv(Path(input_folder).joinpath("trips.txt"), keep_default_na=False)

    calendar_csv, calendar_date_csv, trips_csv, stop_time_csv = cull_services_and_trips(
        calendar_csv,
        calendar_date_csv,
        trips_csv,
        stop_time_csv,
    )

    route_csv['school'] = route_csv['route_id'].apply(route_is_school_only)
    stop_csv['school'] = stop_csv['stop_name'].apply(stop_is_school_only)

    generate_service_id_map(calendar_csv)

    calendar_csv['service_id'] = calendar_csv['service_id'].apply(map_service_id)
    calendar_date_csv['service_id'] = calendar_date_csv['service_id'].apply(map_service_id)
    trips_csv['service_id'] = trips_csv['service_id'].apply(map_service_id)

    route_csv['route_id'] = route_csv['route_id'].apply(map_route_id)
    trips_csv['route_id'] = trips_csv['route_id'].apply(map_route_id)

    route_csv['route_long_name'] = route_csv['route_long_name'].apply(map_route_name)

    route_csv = combine_routes(route_csv)

    Path(output_folder).mkdir(parents=True, exist_ok=True)
    stop_csv.to_csv(Path(output_folder).joinpath("stops.txt"), index=False)
    route_csv.to_csv(Path(output_folder).joinpath("routes.txt"), index=False)
    calendar_csv.to_csv(Path(output_folder).joinpath("calendar.txt"), index=False)
    calendar_date_csv.to_csv(Path(output_folder).joinpath("calendar_dates.txt"), index=False)
    shape_csv.to_csv(Path(output_folder).joinpath("shapes.txt"), index=False)
    stop_time_csv.to_csv(Path(output_folder).joinpath("stop_times.txt"), index=False)
    trips_csv.to_csv(Path(output_folder).joinpath("trips.txt"), index=False)


if __name__ == '__main__':
    cli.add_command(process)
    cli()
