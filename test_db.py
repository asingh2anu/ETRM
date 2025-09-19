# test_db.py
import os
from sqlalchemy import create_engine, text

db = os.getenv("DATABASE_URL") or "postgresql+psycopg2://etrm_user:Skyanu3009@localhost:5432/etrm_db"
print("repr(db):", repr(db))
try:
    engine = create_engine(db)
    with engine.connect() as conn:
        print("SELECT 1 ->", conn.execute(text("SELECT 1")).scalar())
except Exception as e:
    print("DB connection failed:", type(e).__name__, str(e))
