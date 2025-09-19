# db_check.py
import os
from sqlalchemy import create_engine, text

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql+psycopg2://etrm_user:Skyanu3009@localhost:5432/etrm_db")
print("Using DB URL (masked):", DATABASE_URL.replace("://", "://***:***@") if DATABASE_URL else DATABASE_URL)

engine = create_engine(DATABASE_URL, future=True)
with engine.connect() as conn:
    for q in [
        "SELECT version()",
        "SELECT count(*) FROM information_schema.tables WHERE table_schema='public';"
    ]:
        try:
            r = conn.execute(text(q)).all()
            print(q, "=>", r)
        except Exception as e:
            print("Query failed:", q, "error:", e)

    # specific table checks
    for q in [
        "SELECT count(*) FROM public.pipelines;",
        "SELECT count(*) FROM public.pipeline_history;",
        "SELECT id, source_filename, updated_at FROM public.pipelines ORDER BY updated_at DESC LIMIT 3;",
        "SELECT id, filename, ts, inserted_at FROM public.pipeline_history ORDER BY COALESCE(ts, inserted_at) DESC LIMIT 5;"
    ]:
        try:
            r = conn.execute(text(q)).all()
            print(q, "=>", r)
        except Exception as e:
            print("Query failed:", q, "error:", e)
