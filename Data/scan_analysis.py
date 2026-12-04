
"""
PhishGuard AI - scan history manager

Uses DATABASE_URL or MYSQL_URL when provided (Railway/Render).
Otherwise uses the local DB_* settings in Data/Credentials.env.
"""

import os
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from sqlalchemy import (
    JSON, Column, DateTime, Float, Integer, MetaData, String, Table, Text,
    case, create_engine, delete, func, insert, select
)
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / "Credentials.env", override=False)


def build_database_url():
    # Hosted database URL takes priority.
    raw_url = os.getenv("DATABASE_URL") or os.getenv("MYSQL_URL")

    if raw_url:
        parsed_url = make_url(raw_url)

        # Ensure mysql-connector is used by SQLAlchemy.
        if parsed_url.drivername in ("mysql", "mysql+pymysql"):
            parsed_url = parsed_url.set(drivername="mysql+mysqlconnector")

        return parsed_url

    # Local development fallback.
    db_user = os.getenv("DB_USER")
    db_password = os.getenv("DB_PASSWORD")

    if not db_user or db_password is None:
        raise RuntimeError(
            "Set DATABASE_URL/MYSQL_URL or DB_USER and DB_PASSWORD."
        )

    return URL.create(
        "mysql+mysqlconnector",
        username=db_user,
        password=db_password,
        host=os.getenv("DB_HOST", "127.0.0.1"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=os.getenv("DB_NAME", "phishing_database"),
    )


DATABASE_URL = build_database_url()

engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_size=3,
    max_overflow=2,
    connect_args={"connection_timeout": 10},
)

metadata = MetaData()

scanned_url_history = Table(
    "scanned_url_history",
    metadata,
    Column("scan_id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", String(255), nullable=False),
    Column("scanned_url", Text, nullable=False),
    Column("scan_result", String(50), nullable=False),
    Column("confidence_score", Float, nullable=True),
    Column(
        "scan_date",
        DateTime,
        nullable=False,
        server_default=func.current_timestamp(),
    ),
    Column("analysis_details", JSON, nullable=True),
    mysql_engine="InnoDB",
)


def create_scan_history_table() -> None:
    try:
        metadata.create_all(engine, tables=[scanned_url_history], checkfirst=True)
    except SQLAlchemyError as exc:
        raise RuntimeError(f"Could not create scanned_url_history: {exc}") from exc


def _check_user_id(user_id: str) -> str:
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("A non-empty user_id is required.")
    return user_id.strip()


def save_scan(
    user_id: str,
    scanned_url: str,
    scan_result: str,
    confidence_score: Optional[float] = None,
    analysis_details: Optional[dict[str, Any]] = None,
) -> int:
    user_id = _check_user_id(user_id)

    if not isinstance(scanned_url, str) or not scanned_url.strip():
        raise ValueError("scanned_url must not be empty.")
    if not isinstance(scan_result, str) or not scan_result.strip():
        raise ValueError("scan_result must not be empty.")

    if confidence_score is not None:
        confidence_score = float(confidence_score)
        if not 0 <= confidence_score <= 100:
            raise ValueError("confidence_score must be between 0 and 100.")

    if analysis_details is not None and not isinstance(analysis_details, dict):
        raise ValueError("analysis_details must be a dictionary or None.")

    try:
        with engine.begin() as conn:
            result = conn.execute(
                insert(scanned_url_history).values(
                    user_id=user_id,
                    scanned_url=scanned_url.strip(),
                    scan_result=scan_result.strip(),
                    confidence_score=confidence_score,
                    analysis_details=analysis_details,
                )
            )
            return int(result.inserted_primary_key[0])
    except (SQLAlchemyError, TypeError, ValueError) as exc:
        raise RuntimeError(f"Could not save scan: {exc}") from exc


def get_user_scan_history(user_id: str, limit: int = 50, offset: int = 0) -> list[dict]:
    user_id = _check_user_id(user_id)

    if not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("limit must be from 1 to 500.")
    if not isinstance(offset, int) or offset < 0:
        raise ValueError("offset must be zero or greater.")

    statement = (
        select(scanned_url_history)
        .where(scanned_url_history.c.user_id == user_id)
        .order_by(
            scanned_url_history.c.scan_date.desc(),
            scanned_url_history.c.scan_id.desc(),
        )
        .limit(limit)
        .offset(offset)
    )

    try:
        with engine.connect() as conn:
            return [
                dict(row)
                for row in conn.execute(statement).mappings().all()
            ]
    except SQLAlchemyError as exc:
        raise RuntimeError(f"Could not retrieve user history: {exc}") from exc


def get_scan_by_id(user_id: str, scan_id: int) -> Optional[dict]:
    user_id = _check_user_id(user_id)

    if not isinstance(scan_id, int) or scan_id <= 0:
        raise ValueError("scan_id must be a positive integer.")

    statement = select(scanned_url_history).where(
        scanned_url_history.c.user_id == user_id,
        scanned_url_history.c.scan_id == scan_id,
    )
    try:
        with engine.connect() as conn:
            row = conn.execute(statement).mappings().first()
            return dict(row) if row else None
    except SQLAlchemyError as exc:
        raise RuntimeError(f"Could not retrieve scan: {exc}") from exc

def delete_scan(user_id: str, scan_id: int) -> bool:
    user_id = _check_user_id(user_id)

    if not isinstance(scan_id, int) or scan_id <= 0:
        raise ValueError("scan_id must be a positive integer.")

    statement = delete(scanned_url_history).where(
        scanned_url_history.c.user_id == user_id,
        scanned_url_history.c.scan_id == scan_id,
    )
    try:
        with engine.begin() as conn:
            result = conn.execute(statement)
            return result.rowcount > 0
    except SQLAlchemyError as exc:
        raise RuntimeError(f"Could not delete scan: {exc}") from exc

def get_scan_statistics(user_id: str) -> dict:
    """Get result counts for one user, using class 0 = Legitimate and class 1 = Phishing."""
    user_id = _check_user_id(user_id)
    result_col = scanned_url_history.c.scan_result
    statement = select(
        func.count().label("total_scans"),
        func.sum(
            case(
                (result_col.in_(["Legitimate", "Class_0"]), 1),
                else_=0
            )
        ).label("legitimate_scans"),
        func.sum(
            case(
                (result_col.in_(["Phishing", "Class_1"]), 1),
                else_=0
            )
        ).label("phishing_scans"),
        func.sum(
            case((result_col == "Suspicious", 1), else_=0)
        ).label("suspicious_scans"),
        func.sum(
            case((result_col == "Error", 1), else_=0)
        ).label("error_scans"),
    ).where(scanned_url_history.c.user_id == user_id)
    try:
        with engine.connect() as conn:
            row = conn.execute(statement).mappings().one()
            return {
                key: int(value or 0)
                for key, value in row.items()
            }
    except SQLAlchemyError as exc:
        raise RuntimeError(
            f"Could not calculate scan statistics: {exc}"
        ) from exc
    
if __name__ == "__main__":
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
        print("MySQL connection successful!")
        print("Database:", DATABASE_URL.database)
        create_scan_history_table()
        print("Scan history table is ready.")
    except Exception as exc:
        print(f"Database setup failed: {exc}")
    finally:
        engine.dispose()
