# utils/db_conn.py
"""
Simple DB connection helpers used by main.py
Adjust DATABASE_URL or connection creation to match your environment.
"""

from typing import Optional
import os
import psycopg2
import psycopg2.extras

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg2://etrm_user:Skyanu3009@localhost:5432/etrm_db")

def _normalize_pg_url(url: str) -> str:
    # psycopg2 accepts normal postgresql:// or postgresql+psycopg2://
    if url and url.startswith("postgresql+psycopg2://"):
        return "postgresql://" + url.split("://", 1)[1]
    return url

def get_conn():
    """Return a new DB-API connection (psycopg2). Caller should call put_conn(conn) or conn.close()."""
    dburl = _normalize_pg_url(DATABASE_URL)
    if not dburl:
        raise RuntimeError("DATABASE_URL not set")
    # psycopg2.connect accepts a URL
    conn = psycopg2.connect(dburl)
    conn.autocommit = True
    return conn

def put_conn(conn) -> None:
    """Return/close connection. Keep simple for now."""
    try:
        if conn:
            conn.close()
    except Exception:
        pass
