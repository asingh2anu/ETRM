# utils/db_write.py
import json
import datetime
from psycopg2.extras import Json
from utils.db_conn import get_conn, put_conn

def save_pipeline_snapshot(snapshot: dict) -> str:
    """
    Insert a new pipelines row and insert a pipeline_history row referencing it.
    This avoids any unique constraint on source_filename (keeps duplicates).
    snapshot should be: {"ts": "2025-09-08T08:58:35Z", "filename": "xxx", "final_results": { ... }}
    Returns pipeline_id (uuid string) for the inserted pipeline row.
    """
    conn = None
    try:
        conn = get_conn()
        cur = conn.cursor()

        filename = snapshot.get("filename") or "unknown"
        ts = snapshot.get("ts") or (datetime.datetime.utcnow().isoformat() + "Z")
        final_results = snapshot.get("final_results") or {}

        # Insert a new pipeline row (one row per run)
        insert_pipeline_sql = """
        INSERT INTO public.pipelines (source_filename, current_ts, final_results, created_at, updated_at)
        VALUES (%s, %s, %s, now(), now())
        RETURNING id;
        """
        cur.execute(insert_pipeline_sql, (filename, ts, Json(final_results)))
        result = cur.fetchone()
        if result is None:
            raise Exception("No pipeline_id returned from insert_pipeline_sql")
        pipeline_id = result[0]

        # Insert history row that references the pipeline_id
        hist_sql = """
        INSERT INTO public.pipeline_history (pipeline_id, ts, filename, final_results, inserted_at)
        VALUES (%s, %s, %s, %s, now())
        RETURNING id;
        """
        cur.execute(hist_sql, (pipeline_id, ts, filename, Json(final_results)))
        hist_result = cur.fetchone()
        if hist_result is None:
            raise Exception("No history_id returned from hist_sql")
        history_id = hist_result[0]

        conn.commit()
        cur.close()
        return str(pipeline_id)

    except Exception as e:
        if conn:
            conn.rollback()
        raise
    finally:
        if conn:
            put_conn(conn)


def save_pipeline_and_bol(snapshot: dict) -> str:
    """
    Convenience wrapper: saves snapshot and attempts a small ETL into bol_records
    extracting a few known fields. Not required; use if you want normalized rows.
    """
    pipeline_id = save_pipeline_snapshot(snapshot)

    # light-weight extraction and insert into bol_records
    final_results = snapshot.get("final_results") or {}
    def get_key(k):
        return final_results.get(k) or None

    # parse numeric cleaning helper
    def _clean_num(s):
        if not s:
            return None
        import re
        s2 = re.sub(r"[^0-9.\-]", "", str(s))
        return float(s2) if s2 not in ("", ".", "-") else None

    conn = None
    try:
        conn = get_conn()
        cur = conn.cursor()
        insert_sql = """
        INSERT INTO public.bol_records (
          pipeline_id, source_filename, ts, bill_of_lading_no, car_number, shipper,
          consignee, origin_station, destination_station, product, load_date,
          gross_weight_lbs, net_weight_lbs, net_gallons, seals, final_results, created_at
        ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
        RETURNING id;
        """
        seals_arr = None
        seals_raw = final_results.get("Seals") or final_results.get("SealNumber") or ""
        if isinstance(seals_raw, list):
            seals_arr = seals_raw
        elif isinstance(seals_raw, str) and seals_raw.strip():
            seals_arr = [s.strip() for s in seals_raw.replace("\n", ",").split(",") if s.strip()]
        else:
            seals_arr = []

        load_date = final_results.get("Load Date") or final_results.get("load_date") or None
        # best-effort cast of load_date to date in DB (pass string, DB will cast if valid)
        cur.execute(insert_sql, (
            pipeline_id,
            snapshot.get("filename"),
            snapshot.get("ts"),
            final_results.get("Bill of Lading #"),
            final_results.get("Car Number"),
            final_results.get("Shipper"),
            final_results.get("Consignee"),
            final_results.get("Origin Station"),
            final_results.get("Destination Station"),
            final_results.get("Product"),
            load_date,
            _clean_num(final_results.get("Gross Weight")),
            _clean_num(final_results.get("Net Weight")),
            _clean_num(final_results.get("Net Gallons") or final_results.get("NetGallons") or final_results.get("Net Gallons")),
            seals_arr,
            Json(final_results)
        ))
        cur.fetchone()
        conn.commit()
        cur.close()
    except Exception:
        if conn:
            conn.rollback()
    finally:
        if conn:
            put_conn(conn)

    return pipeline_id
