"""Run python -m src.database.seed to prepare tomorrow's repair simulation."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import create_engine, make_url, select
from sqlalchemy.exc import SQLAlchemyError

from src.config import Settings
from src.models.schema import Customer, FinalSchedule, Technician, Visit, WaitingListEntry

IST = ZoneInfo("Asia/Kolkata")
TECHS = ("Neeraj Kapoor", "Sana Qureshi", "Vikram Das")
# Name, locality, landmark, language, appliance, fault, availability start, technician.
# None denotes a waiting request. Each availability window lasts two hours.
CASES = (
    ("Meera Joshi", "Dwarka Sector 6", "Central Market", "Hindi", "Refrigerator", "Freezer icing up", 9, 1),
    ("Rohit Batra", "Dwarka Sector 10", "Metro Gate 2", "English", "Washing machine", "Drum will not spin", 11, 1),
    ("Priya Nair", "Dwarka Sector 12", "City Centre Mall", "English", "Microwave", "Turns but does not heat", 14, 1),
    ("Anil Sethi", "Dwarka Sector 14", "Sports Complex", "Hindi", "Water heater", "Trips breaker", 16, 1),
    ("Farah Khan", "Lajpat Nagar", "Central Market", "Hindi", "Water purifier", "Low water flow", 9, 2),
    ("Kavya Rao", "Defence Colony", "Main Market", "English", "Dishwasher", "Water remains after cycle", 11, 2),
    ("Dev Malhotra", "South Extension", "Metro Gate 1", "Hindi", "Split AC", "Indoor unit leaking", 14, 2),
    ("Tara Bose", "Rohini Sector 7", "M2K Cinema", "English", "Refrigerator", "Compressor rattles", 9, 3),
    ("Arun Verma", "Rohini Sector 9", "Japanese Park", "Hindi", "Washing machine", "Drain pump blocked", 11, 3),
    ("Isha Jain", "Pitampura", "TV Tower", "English", "Kitchen chimney", "Weak suction", 16, 3),
    ("Nitin Yadav", "Saket", "Anupam Cinema", "Hindi", "Water heater", "No hot water", 16, None),
    ("Riya Sen", "Pitampura", "Netaji Subhash Place", "English", "Microwave", "Keypad unresponsive", 14, None),
    ("Pooja Arora", "Dwarka Sector 9", "Metro Gate 1", "Hindi", "Water purifier", "Filter alarm", 11, None),
    ("Kabir Gill", "Kalkaji", "Nehru Place Metro", "English", "Split AC", "Poor cooling", 14, None),
)


def dataset(day: date):
    """Stable negative IDs keep simulation data separate from serial IDs."""
    rows = {model: [] for model in (Customer, Technician, Visit, WaitingListEntry, FinalSchedule)}
    for i, name in enumerate(TECHS, 1):
        rows[Technician].append(dict(id=-i, name=name, phone=f"SIM-TECH-{i}"))
    for i, case in enumerate(CASES, 1):
        name, area, landmark, language, appliance, issue, hour, tech = case
        start = datetime.combine(day, time(hour), IST)
        rows[Customer].append(dict(
            id=-i, name=name, phone=f"SIM-CUSTOMER-{i:02}", address=f"Demo Flat {i}, {area}, Delhi",
            landmark=landmark, preferred_language=language,
        ))
        rows[Visit].append(dict(
            id=-i, customer_id=-i, appliance=appliance, issue=issue,
            requested_at=start, available_until=start + timedelta(hours=2),
        ))
        if tech is None:
            rows[WaitingListEntry].append(dict(id=-i, visit_id=-i))
        else:
            rows[FinalSchedule].append(dict(
                id=-i, visit_id=-i, technician_id=-tech,
                starts_at=start, ends_at=start + timedelta(minutes=90),
            ))
    return rows


def write_rows(conn, day: date) -> int:
    """Insert missing rows and roll only unchanged simulation slots forward."""
    changes = 0
    for model, records in dataset(day).items():
        table = model.__table__
        for record in records:
            key = table.c.id == record["id"]
            existing = conn.execute(select(table).where(key)).mappings().one_or_none()
            if existing is None:
                conn.execute(table.insert().values(**record))
                changes += 1
                continue
            updates = {}
            for field, value in record.items():
                current = existing[field]
                if isinstance(value, datetime):
                    if current is not None and current.tzinfo is None:
                        current = current.replace(tzinfo=IST)
                    if current != value:
                        updates[field] = value
                elif current != value:
                    raise ValueError(f"Conflicting simulation ID in {table.name}")
            if updates:
                if existing["status"].value not in ("pending", "scheduled"):
                    raise ValueError("Cannot move a processed simulation visit")
                conn.execute(table.update().where(key).values(**updates))
                changes += 1
    return changes


def seed():
    url = make_url(Settings().require_postgres().database_url.get_secret_value())
    if url.database != "voice_ai_agent" or url.get_backend_name() != "postgresql":
        raise ValueError("Expected voice_ai_agent on PostgreSQL")
    engine = create_engine(url.set(drivername="postgresql+psycopg"), hide_parameters=True)
    day = datetime.now(IST).date() + timedelta(days=1)
    try:
        with engine.begin() as conn:
            if conn.exec_driver_sql("SELECT current_database()").scalar_one() != "voice_ai_agent":
                raise ValueError("Unexpected database")
            conn.exec_driver_sql("SET LOCAL search_path TO public")
            conn.exec_driver_sql("SELECT pg_advisory_xact_lock(8429164)")
            conn.exec_driver_sql(
                "ALTER TABLE customers ADD COLUMN IF NOT EXISTS landmark VARCHAR, "
                "ADD COLUMN IF NOT EXISTS preferred_language VARCHAR"
            )
            conn.exec_driver_sql(
                "ALTER TABLE visits ADD COLUMN IF NOT EXISTS available_until TIMESTAMPTZ"
            )
            count = write_rows(conn, day)
        print(f"Simulation date {day} Asia/Kolkata. Rows changed: {count}")
    finally:
        engine.dispose()


if __name__ == "__main__":
    try:
        seed()
    except (ValueError, SQLAlchemyError) as exc:
        raise SystemExit(f"Seed failed ({type(exc).__name__}). Check configuration and ID conflicts.") from None
