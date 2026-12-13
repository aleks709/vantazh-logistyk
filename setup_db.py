"""
setup_db.py — розгортання бази даних:
  1) створює config.env з випадковими паролями (якщо його немає);
  2) створює роль-власника і базу (з ключем --reset — видаляє стару базу);
  3) застосовує міграції migrations/V*.sql (migrate.py);
  4) встановлює паролі ролей freight_app і freight_report;
  5) для нової бази — наповнює тестовими даними (seed.py).
    python3 setup_db.py --reset     перестворити базу з нуля і заповнити даними
    python3 setup_db.py             створити, якщо немає, або лише застосувати нові міграції
"""
import sys
import psycopg2
from psycopg2 import sql

import config
config.ensure_env_file()
import migrate


def main():
    reset = "--reset" in sys.argv
    db, owner = config.get("DB_NAME"), config.get("DB_OWNER")
    sp = migrate.server_params("postgres")
    print(f"Сервер PostgreSQL: {sp['host']}:{sp['port']}, користувач {sp['user']}")
    conn = psycopg2.connect(**sp)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("SHOW server_version")
    print("  версія", cur.fetchone()[0])
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (owner,))
    if not cur.fetchone():
        cur.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(owner)))
        print(f"✔ Створено роль {owner} (власник схеми)")
    cur.execute(sql.SQL("ALTER ROLE {} PASSWORD %s").format(sql.Identifier(owner)), (config.get("DB_OWNER_PASSWORD"),))
    cur.execute("SELECT 1 FROM pg_database WHERE datname=%s", (db,))
    exists = bool(cur.fetchone())
    if exists and reset:
        cur.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s AND pid<>pg_backend_pid()", (db,))
        cur.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))
        print(f"✔ Стару базу {db} видалено")
        exists = False
    fresh = not exists
    if fresh:
        cur.execute(sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' TEMPLATE template0")
                    .format(sql.Identifier(db), sql.Identifier(owner)))
        print(f"✔ Створено базу {db}")
    conn.close()

    conn = psycopg2.connect(**migrate.server_params(db))
    print("Міграції:")
    if not migrate.apply(conn, owner):
        print("  нових міграцій немає")
    cur = conn.cursor()
    for role, key in (("freight_app", "APP_DB_PASSWORD"), ("freight_report", "REPORT_DB_PASSWORD")):
        cur.execute(sql.SQL("ALTER ROLE {} PASSWORD %s").format(sql.Identifier(role)), (config.get(key),))
    conn.commit()

    if fresh:
        cur.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(owner)))
        import seed
        stats = seed.run(conn)
        print("✔ Тестові дані:")
        for name, cnt in stats:
            print(f"    {name:<22} {cnt}")
    cur.execute("RESET ROLE")
    cur.execute("""SELECT
        (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'),
        (SELECT COUNT(*) FROM information_schema.views  WHERE table_schema='public'),
        (SELECT COUNT(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND NOT t.tgisinternal),
        (SELECT COUNT(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          JOIN pg_roles r ON r.oid = p.proowner WHERE n.nspname='public' AND r.rolname = %s),
        (SELECT COUNT(*) FROM pg_indexes WHERE schemaname='public')""", (owner,))
    t, v, tr, fn, ix = cur.fetchone()
    print(f"✔ У базі: {t} таблиць, {v} представлень, {tr} тригерів, {fn} функцій, {ix} індексів")
    conn.close()
    print(f"\nГотово. Запуск сайту: python3 app.py → http://127.0.0.1:{config.get('APP_PORT')}")


if __name__ == "__main__":
    main()
