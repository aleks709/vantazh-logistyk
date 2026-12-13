"""
migrate.py — власний мінімальний механізм міграцій схеми БД.

Кожен файл migrations/VNNN__опис.sql застосовується один раз в окремій транзакції;
факт застосування і контрольна сума SHA-256 записуються в таблицю schema_migrations.
Повторний запуск застосовує лише нові міграції, тому дані не втрачаються.
Файли з першим рядком «-- run-as: superuser» виконуються від імені суперкористувача
(створення ролей і розширень), решта — від імені власника схеми (SET LOCAL ROLE).

    python3 migrate.py            застосувати нові міграції
    python3 migrate.py --status   показати стан
"""
import getpass
import hashlib
import sys
from pathlib import Path
import psycopg2

import config

MIGRATIONS = Path(__file__).resolve().parent / "migrations"


def server_params(dbname):
    p = dict(host=config.get("PGHOST"), port=int(config.get("PGPORT")), dbname=dbname,
             user=config.get("PGSUPERUSER") or getpass.getuser())
    if config.get("PGPASSWORD"):
        p["password"] = config.get("PGPASSWORD")
    return p


def files():
    return sorted(MIGRATIONS.glob("V*__*.sql"))


def ensure_table(cur, owner):
    cur.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
                       version     VARCHAR(10) PRIMARY KEY,
                       description VARCHAR(200) NOT NULL,
                       checksum    CHAR(64)     NOT NULL,
                       applied_at  TIMESTAMPTZ  NOT NULL DEFAULT now())""")
    cur.execute(f"ALTER TABLE schema_migrations OWNER TO {owner}")


def apply(conn, owner, verbose=True):
    cur = conn.cursor()
    ensure_table(cur, owner)
    conn.commit()
    cur.execute("SELECT version, checksum FROM schema_migrations")
    done = dict(cur.fetchall())
    applied = []
    for f in files():
        version, desc = f.stem.split("__", 1)
        sql = f.read_text(encoding="utf-8")
        checksum = hashlib.sha256(sql.encode()).hexdigest()
        if version in done:
            if done[version] != checksum:
                print(f"  ! {f.name}: файл змінено після застосування (контрольна сума не збігається)")
            continue
        as_super = sql.lstrip().startswith("-- run-as: superuser")
        try:
            if not as_super:
                cur.execute(f"SET LOCAL ROLE {owner}")
            cur.execute(sql)
            cur.execute("RESET ROLE")
            cur.execute("INSERT INTO schema_migrations (version, description, checksum) VALUES (%s,%s,%s)",
                        (version, desc.replace("_", " "), checksum))
            conn.commit()
        except psycopg2.Error as e:
            conn.rollback()
            raise SystemExit(f"  ✗ {f.name}: {e.diag.message_primary if e.diag else e}")
        applied.append(f.name)
        if verbose:
            print(f"  ✔ {f.name}{'  (суперкористувач)' if as_super else ''}")
    return applied


def status(conn):
    cur = conn.cursor()
    cur.execute("SELECT to_regclass('schema_migrations') IS NOT NULL")
    exists = cur.fetchone()[0]
    done = {}
    if exists:
        cur.execute("SELECT version, applied_at FROM schema_migrations")
        done = dict(cur.fetchall())
    for f in files():
        v = f.stem.split("__")[0]
        print(f"  {'✔' if v in done else '·'} {f.name:<34} {done[v]:%d.%m.%Y %H:%M}" if v in done
              else f"  · {f.name:<34} не застосовано")


if __name__ == "__main__":
    conn = psycopg2.connect(**server_params(config.get("DB_NAME")))
    if "--status" in sys.argv:
        status(conn)
    else:
        print("Міграції:")
        if not apply(conn, config.get("DB_OWNER")):
            print("  Нових міграцій немає — схема актуальна.")
    conn.close()
