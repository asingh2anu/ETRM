# utils/db_conn.py
import os
from psycopg2 import pool
from dotenv import load_dotenv

load_dotenv()  # read .env in project root

PG = {
    "host": os.getenv("PG_HOST", "localhost"),
    "port": int(os.getenv("PG_PORT", 5432)),
    "dbname": os.getenv("PG_DB", "etrm_db"),
    "user": os.getenv("PG_USER", "postgres"),
    "password": os.getenv("PG_PASSWORD", "")
}

# Simple connection pool to reuse connections in FastAPI
_pg_pool = None

def get_pool(minconn=1, maxconn=5):
    global _pg_pool
    if _pg_pool is None:
        _pg_pool = pool.ThreadedConnectionPool(
            minconn,
            maxconn,
            host=PG["host"],
            port=PG["port"],
            dbname=PG["dbname"],
            user=PG["user"],
            password=PG["password"],
        )
    return _pg_pool

def get_conn():
    p = get_pool()
    return p.getconn()

def put_conn(conn):
    p = get_pool()
    p.putconn(conn)
