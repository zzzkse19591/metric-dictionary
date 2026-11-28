"""csv/ 폴더의 CSV 12개로 SQLite 데이터베이스(telco.db)를 다시 만든다.

사용법:
    python tools/build_telco_db.py                 # csv/ -> telco.db
    python tools/build_telco_db.py --csv-dir X --db Y

동작:
  1. 임시 파일에 스키마(STRICT 테이블, PK·FK·UNIQUE·NOT NULL·형식 CHECK)를 만든다.
  2. CSV 헤더가 스키마와 정확히 같은지 확인하고, 값을 타입대로 바꿔 넣는다.
     - 빈 칸은 NULL 허용 컬럼에서만 NULL, 그 밖에는 오류.
     - true/false -> 1/0, 숫자·날짜 형식이 어긋나면 오류(파일·행·컬럼을 알려줌).
  3. PRAGMA foreign_key_check 로 외래 키를 어기는 행을 센다.
  4. 테이블마다 CSV 행 수 · DB 행 수 · FK 위반 행 수를 표로 출력한다.
  5. 행 수가 다르거나 FK 위반이 있으면 기존 telco.db 는 그대로 두고 실패(종료 코드 1).
     문제가 없을 때만 임시 파일을 telco.db 로 바꿔 넣는다.
"""
import argparse
import csv
import os
import re
import sqlite3
import sys

# ---------------------------------------------------------------- 스키마 정의
# 컬럼: (이름, 타입, NULL 허용 여부)
# 타입: text | int | real | bool(0/1) | date(YYYY-MM-DD) | ts(YYYY-MM-DD HH:MM:SS) | ym(YYYY-MM)
# 순서는 FK 가 가리키는 테이블이 먼저 오도록 둔다.
N, NN = True, False
SCHEMA = {
    "agents": {
        "columns": [("agent_id", "text", NN), ("team", "text", NN), ("hire_date", "date", NN),
                    ("job_satisfaction", "real", NN), ("burnout_score", "real", NN),
                    ("training_hours", "real", NN), ("is_resigned", "bool", NN)],
        "pk": ["agent_id"],
    },
    "campaigns": {
        "columns": [("campaign_id", "text", NN), ("campaign_name", "text", NN),
                    ("acquisition_channel", "text", NN), ("objective", "text", NN),
                    ("start_date", "date", NN), ("end_date", "date", NN),
                    ("target_segment", "text", NN), ("total_budget", "int", NN)],
        "pk": ["campaign_id"],
    },
    "experiments": {
        "columns": [("experiment_id", "text", NN), ("experiment_name", "text", NN),
                    ("hypothesis", "text", NN), ("target_funnel_step", "text", NN),
                    ("primary_metric", "text", NN), ("guardrail_metric", "text", NN),
                    ("start_date", "date", NN), ("end_date", "date", NN)],
        "pk": ["experiment_id"],
    },
    "customers": {
        "columns": [("customer_id", "text", NN), ("customer_name", "text", NN),
                    ("visitor_id", "text", N), ("signup_date", "date", NN),
                    ("acquisition_channel", "text", NN), ("campaign_id", "text", N),
                    ("plan_type", "text", NN), ("monthly_fee", "int", NN),
                    ("age_group", "text", NN), ("region", "text", NN), ("device_os", "text", NN),
                    ("is_churned", "bool", NN), ("churn_date", "date", N)],
        "pk": ["customer_id"],
        "unique": [["visitor_id"]],
        "fk": [("campaign_id", "campaigns", "campaign_id")],
    },
    "ad_spend": {
        "columns": [("campaign_id", "text", NN), ("spend_date", "date", NN),
                    ("impressions", "int", NN), ("clicks", "int", NN), ("spend", "int", NN)],
        "pk": ["campaign_id", "spend_date"],
        "fk": [("campaign_id", "campaigns", "campaign_id")],
    },
    "support_tickets": {
        "columns": [("ticket_id", "text", NN), ("customer_id", "text", NN), ("agent_id", "text", NN),
                    ("created_date", "date", NN), ("contact_channel", "text", NN),
                    ("ticket_category", "text", NN), ("duration_min", "int", NN),
                    ("resolution_hours", "real", NN), ("status", "text", NN),
                    ("is_recontact", "bool", NN)],
        "pk": ["ticket_id"],
        "fk": [("customer_id", "customers", "customer_id"), ("agent_id", "agents", "agent_id")],
    },
    "csat_survey": {
        "columns": [("survey_id", "text", NN), ("ticket_id", "text", NN), ("customer_id", "text", NN),
                    ("survey_date", "date", NN), ("csat", "int", NN), ("nps", "int", NN),
                    ("comment", "text", N)],
        "pk": ["survey_id"],
        "unique": [["ticket_id"]],
        "fk": [("ticket_id", "support_tickets", "ticket_id"), ("customer_id", "customers", "customer_id")],
    },
    "voc": {
        "columns": [("voc_id", "text", NN), ("customer_id", "text", NN), ("received_date", "date", NN),
                    ("contact_channel", "text", NN), ("voc_type", "text", NN),
                    ("voc_category", "text", NN), ("content", "text", NN), ("sentiment", "text", NN)],
        "pk": ["voc_id"],
        "fk": [("customer_id", "customers", "customer_id")],
    },
    "usage_monthly": {
        "columns": [("customer_id", "text", NN), ("year_month", "ym", NN), ("data_gb", "real", NN),
                    ("voice_min", "int", NN), ("sms_count", "int", NN), ("billing_amount", "int", NN),
                    ("app_login_count", "int", NN), ("service_count", "int", NN),
                    ("is_active", "bool", NN)],
        "pk": ["customer_id", "year_month"],
        "fk": [("customer_id", "customers", "customer_id")],
    },
    "sessions": {
        "columns": [("session_id", "text", NN), ("visitor_id", "text", NN), ("session_date", "date", NN),
                    ("acquisition_channel", "text", NN), ("campaign_id", "text", N),
                    ("device", "text", NN), ("is_first_visit", "bool", NN), ("duration_sec", "int", NN)],
        "pk": ["session_id"],
        "fk": [("campaign_id", "campaigns", "campaign_id")],
        "index": [["visitor_id"]],  # 방문자 테이블이 없어 FK 대신 인덱스만 둔다
    },
    "funnel_events": {
        "columns": [("event_id", "text", NN), ("visitor_id", "text", NN), ("session_id", "text", NN),
                    ("event_timestamp", "ts", NN), ("event_date", "date", NN),
                    ("funnel_step", "text", NN), ("step_order", "int", NN)],
        "pk": ["event_id"],
        "fk": [("session_id", "sessions", "session_id")],
        "index": [["visitor_id"]],
    },
    "experiment_assignments": {
        "columns": [("experiment_id", "text", NN), ("visitor_id", "text", NN),
                    ("variant", "text", NN), ("assigned_at", "date", NN)],
        "pk": ["experiment_id", "visitor_id"],
        "fk": [("experiment_id", "experiments", "experiment_id")],
        "index": [["visitor_id"]],
    },
}

SQL_TYPE = {"text": "TEXT", "int": "INTEGER", "real": "REAL", "bool": "INTEGER",
            "date": "TEXT", "ts": "TEXT", "ym": "TEXT"}
D4, D2 = "[0-9][0-9][0-9][0-9]", "[0-9][0-9]"
GLOB = {"date": f"{D4}-{D2}-{D2}", "ts": f"{D4}-{D2}-{D2} {D2}:{D2}:{D2}", "ym": f"{D4}-{D2}"}

RE_INT = re.compile(r"^-?\d+$")
RE_REAL = re.compile(r"^-?\d+(\.\d+)?$")
RE_FMT = {"date": re.compile(r"^\d{4}-\d{2}-\d{2}$"),
          "ts": re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$"),
          "ym": re.compile(r"^\d{4}-\d{2}$")}


class LoadError(Exception):
    pass


def ddl(table, spec):
    lines = []
    for name, typ, nullable in spec["columns"]:
        col = f"    {name} {SQL_TYPE[typ]}"
        if not nullable:
            col += " NOT NULL"
        if typ == "bool":
            col += f" CHECK ({name} IN (0, 1))"
        elif typ in GLOB:
            col += f" CHECK ({name} GLOB '{GLOB[typ]}')"
        lines.append(col)
    lines.append(f"    PRIMARY KEY ({', '.join(spec['pk'])})")
    for cols in spec.get("unique", []):
        lines.append(f"    UNIQUE ({', '.join(cols)})")
    for col, rt, rc in spec.get("fk", []):
        lines.append(f"    FOREIGN KEY ({col}) REFERENCES {rt}({rc})")
    stmts = [f"CREATE TABLE {table} (\n" + ",\n".join(lines) + "\n) STRICT;"]
    idx_cols = [[c] for c, _, _ in spec.get("fk", [])] + spec.get("index", [])
    for cols in idx_cols:
        if cols == spec["pk"][:len(cols)] or cols in spec.get("unique", []):
            continue  # PK 앞부분이나 UNIQUE 는 이미 인덱스가 있다
        stmts.append(f"CREATE INDEX idx_{table}_{'_'.join(cols)} ON {table}({', '.join(cols)});")
    return stmts


def convert(value, typ, nullable, where):
    if value == "":
        if nullable:
            return None
        raise LoadError(f"{where}: 빈 칸인데 NOT NULL 컬럼입니다")
    if typ == "text":
        return value
    if typ == "int":
        if not RE_INT.match(value):
            raise LoadError(f"{where}: 정수가 아닙니다: {value!r}")
        return int(value)
    if typ == "real":
        if not RE_REAL.match(value):
            raise LoadError(f"{where}: 숫자가 아닙니다: {value!r}")
        return float(value)
    if typ == "bool":
        if value == "true":
            return 1
        if value == "false":
            return 0
        raise LoadError(f"{where}: true/false 가 아닙니다: {value!r}")
    if not RE_FMT[typ].match(value):
        raise LoadError(f"{where}: {typ} 형식이 아닙니다: {value!r}")
    return value


def load_table(con, csv_dir, table, spec):
    path = os.path.join(csv_dir, f"{table}.csv")
    if not os.path.exists(path):
        raise LoadError(f"{path} 가 없습니다")
    cols = spec["columns"]
    names = [c[0] for c in cols]
    with open(path, encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header != names:
            raise LoadError(f"{table}.csv 헤더가 스키마와 다릅니다\n  CSV:    {header}\n  스키마: {names}")
        rows = []
        for lineno, rec in enumerate(reader, start=2):
            if len(rec) != len(cols):
                raise LoadError(f"{table}.csv {lineno}행: 열 개수 {len(rec)} (기대 {len(cols)})")
            rows.append(tuple(convert(v, typ, nl, f"{table}.csv {lineno}행 {name}")
                              for v, (name, typ, nl) in zip(rec, cols)))
    sql = f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})"
    try:
        con.executemany(sql, rows)
    except sqlite3.IntegrityError as e:
        raise LoadError(f"{table}: 넣는 중 제약 위반 (PK/UNIQUE/CHECK): {e}") from e
    return len(rows)


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description="csv/ 의 CSV 로 telco.db 를 다시 만든다")
    ap.add_argument("--csv-dir", default=os.path.join(root, "csv"))
    ap.add_argument("--db", default=os.path.join(root, "telco.db"))
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    tmp = args.db + ".building"
    if os.path.exists(tmp):
        os.remove(tmp)
    con = sqlite3.connect(tmp)
    ok = True
    try:
        con.execute("PRAGMA foreign_keys = OFF")  # 다 넣은 뒤 foreign_key_check 로 한꺼번에 센다
        for table, spec in SCHEMA.items():
            for stmt in ddl(table, spec):
                con.execute(stmt)
        csv_rows = {}
        for table, spec in SCHEMA.items():
            csv_rows[table] = load_table(con, args.csv_dir, table, spec)
        con.commit()

        fk_bad = {t: 0 for t in SCHEMA}
        for t, *_ in con.execute("PRAGMA foreign_key_check"):
            fk_bad[t] += 1
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]

        print(f"{'테이블':<24}{'CSV 행':>10}{'DB 행':>10}{'FK 위반':>9}")
        for t in SCHEMA:
            n_db = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            flag = "" if n_db == csv_rows[t] and fk_bad[t] == 0 else "  <-- 확인 필요"
            ok &= not flag
            print(f"{t:<24}{csv_rows[t]:>10,}{n_db:>10,}{fk_bad[t]:>9,}{flag}")
        print(f"integrity_check: {integrity}")
        ok &= integrity == "ok"
    except LoadError as e:
        print(f"실패: {e}", file=sys.stderr)
        ok = False
    finally:
        con.close()

    if not ok:
        print(f"문제가 있어 {args.db} 는 바꾸지 않았습니다 (임시 파일: {tmp})", file=sys.stderr)
        sys.exit(1)
    os.replace(tmp, args.db)
    print(f"완료: {args.db}")


if __name__ == "__main__":
    main()
