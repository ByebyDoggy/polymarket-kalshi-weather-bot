#!/usr/bin/env python3
"""
Migration script: Create aviation_weather table if not exists.

This script is idempotent - safe to run multiple times.
Run from project root with virtualenv activated:

    python scripts/migrate_aviation_weather_schema.py
"""
import sys
from pathlib import Path

# Add project root to path
project_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

from backend.models.database import engine, Base, AviationWeather
from sqlalchemy import inspect

def main():
    print("Aviation Weather Schema Migration")
    print("=" * 40)

    inspector = inspect(engine)

    # Check if table exists
    table_name = "aviation_weather"
    existing_tables = inspector.get_table_names()

    if table_name in existing_tables:
        print(f"Table '{table_name}' already exists.")

        # Check columns
        try:
            columns = [col["name"] for col in inspector.get_columns(table_name)]
            print(f"Existing columns: {', '.join(columns)}")

            # Verify expected columns exist
            expected_columns = [
                "id", "timestamp", "station_icao", "data_type", "raw_json",
                "observation_time", "temperature_c", "dewpoint_c",
                "wind_dir", "wind_speed", "wind_gust", "visibility",
                "valid_from", "valid_to", "taf_max_temp_c", "taf_min_temp_c",
                "forecast_periods",
            ]

            missing = [col for col in expected_columns if col not in columns]
            if missing:
                print(f"WARNING: Missing columns: {', '.join(missing)}")
                print("Consider dropping and recreating the table, or adding columns manually.")
            else:
                print("All expected columns present.")

        except Exception as e:
            print(f"Error inspecting table: {e}")

        print("\nMigration: SKIPPED (table exists)")
        return

    # Create table
    print(f"Creating table '{table_name}'...")
    try:
        AviationWeather.__table__.create(engine)
        print(f"SUCCESS: Table '{table_name}' created.")

        # Verify
        new_tables = inspector.get_table_names()
        if table_name in new_tables:
            columns = [col["name"] for col in inspector.get_columns(table_name)]
            print(f"Columns: {', '.join(columns)}")
        else:
            print("WARNING: Table creation may have failed - not found in inspector.")

    except Exception as e:
        print(f"ERROR: Failed to create table: {e}")
        return 1

    print("\nMigration: COMPLETE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
