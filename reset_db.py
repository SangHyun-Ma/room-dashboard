# -*- coding: utf-8 -*-
"""Talos DB 더미데이터 초기화.
   기존 데이터(soft-delete 포함)를 모두 비우고 dummy_data.sql 을 다시 적재한다.
   dummy_data.sql 은 INSERT 뿐이라 그대로 실행하면 PK 충돌 → 먼저 DELETE 후 INSERT.

   실행:  python reset_db.py
   접속정보는 talos_server.py 와 동일(환경변수로 오버라이드 가능).
"""
import os, sys
import pymysql, pymysql.cursors

DIR = os.path.dirname(os.path.abspath(__file__))
SQL = os.path.join(DIR, "dummy_data.sql")

DB = dict(
    host=os.getenv("TALOS_DB_HOST", "101.79.20.218"),
    port=int(os.getenv("TALOS_DB_PORT", "3306")),
    user=os.getenv("TALOS_DB_USER", "app_user"),
    password=os.getenv("TALOS_DB_PASS", "amt202100!"),
    database=os.getenv("TALOS_DB_NAME", "talos"),
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
)
# 비우는 순서: 자식 → 부모 (FK 안전)
TABLES = ["issue_photos", "issues", "cleaning_tasks", "rooms", "housekeepers"]


def statements(path):
    raw = open(path, encoding="utf-8").read()
    body = "\n".join(l for l in raw.splitlines() if not l.strip().startswith("--"))
    return [s.strip() for s in body.split(";") if s.strip()]


def main():
    if not os.path.exists(SQL):
        print("dummy_data.sql not found:", SQL); sys.exit(1)
    stmts = statements(SQL)
    conn = pymysql.connect(autocommit=False, **DB)
    cur = conn.cursor()
    try:
        cur.execute("SET FOREIGN_KEY_CHECKS=0")
        for t in TABLES:
            cur.execute(f"DELETE FROM `{t}`")
        cur.execute("SET FOREIGN_KEY_CHECKS=1")
        for st in stmts:
            cur.execute(st)
        conn.commit()
        print("RESET OK")
        for t in ["rooms", "housekeepers", "cleaning_tasks", "issues", "issue_photos"]:
            cur.execute(f"SELECT COUNT(*) AS n FROM `{t}`")
            print(f"  {t:15} {cur.fetchone()['n']}")
        cur.execute("SELECT status, COUNT(*) AS n FROM rooms GROUP BY status ORDER BY status")
        print("  rooms by status:", {r["status"]: r["n"] for r in cur.fetchall()})
    except Exception as e:
        conn.rollback()
        print("FAIL (rolled back):", repr(e)); sys.exit(2)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
