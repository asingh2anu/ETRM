# load_payload.py
import os
import json
import psycopg2
from psycopg2.extras import Json, register_default_jsonb
from dotenv import load_dotenv

load_dotenv()  # reads .env in current directory

register_default_jsonb()

DB = {
    "host": os.getenv("PG_HOST", "localhost"),
    "port": int(os.getenv("PG_PORT", 5432)),
    "dbname": os.getenv("PG_DB", "etrm_db"),
    "user": os.getenv("PG_USER", "postgres"),
    "password": os.getenv("PG_PASSWORD", "")
}

PAYLOAD_FILENAME = "payload.json"  # put your JSON into this file

def create_conn():
    conn = psycopg2.connect(
        host=DB["host"],
        port=DB["port"],
        dbname=DB["dbname"],
        user=DB["user"],
        password=DB["password"],
    )
    return conn

def insert_pipeline(conn, current):
    cur = conn.cursor()
    current_ts = current.get("ts")
    source_filename = current.get("filename", "pipeline_store.json")
    final_results = current.get("final_results", {}) or {}

    cur.execute("""
        INSERT INTO pipelines (source_filename, current_ts, final_results)
        VALUES (%s, %s, %s)
        RETURNING id
    """, (source_filename, current_ts, Json(final_results)))
    pipeline_id = cur.fetchone()[0]
    cur.close()
    return pipeline_id

def insert_history(conn, pipeline_id, history_list):
    cur = conn.cursor()
    for h in history_list:
        ts = h.get("ts")
        filename = h.get("filename")
        fr = h.get("final_results", {}) or {}
        cur.execute("""
            INSERT INTO pipeline_history (pipeline_id, ts, filename, final_results)
            VALUES (%s, %s, %s, %s)
        """, (pipeline_id, ts, filename, Json(fr)))
    cur.close()

def main():
    if not os.path.exists(PAYLOAD_FILENAME):
        raise SystemExit(f"Missing {PAYLOAD_FILENAME} in current folder.")

    with open(PAYLOAD_FILENAME, "r", encoding="utf-8") as f:
        payload = json.load(f)

    conn = create_conn()
    try:
        # Use a transaction
        conn.autocommit = False
        current = payload.get("current", {})
        pipeline_id = insert_pipeline(conn, current)
        history = payload.get("history", [])
        if history:
            insert_history(conn, pipeline_id, history)
        conn.commit()
        print("Loaded payload. pipeline_id:", pipeline_id)
    except Exception as e:
        conn.rollback()
        raise
    finally:
        conn.close()

if __name__ == "__main__":
    main()
