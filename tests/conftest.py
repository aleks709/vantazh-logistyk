"""Спільні фікстури: підключення до розгорнутої тестової бази і тестовий клієнт Flask.
Кожен тест БД виконується в транзакції, яку наприкінці відкочено, — робочі дані не змінюються."""
import os
import sys
from pathlib import Path
import pytest
import psycopg2
import psycopg2.extras

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import config  # noqa: E402
import migrate  # noqa: E402


@pytest.fixture()
def db():
    """З'єднання від імені ролі застосунку freight_app (перевіряються і права доступу)."""
    conn = psycopg2.connect(config.app_dsn())
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT set_config('app.user_id', (SELECT id::text FROM users WHERE email='dispatcher@freight.ua'), TRUE)")
    yield cur
    conn.rollback()
    conn.close()


@pytest.fixture()
def admin_db():
    conn = psycopg2.connect(**migrate.server_params(config.get("DB_NAME")))
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    yield cur
    conn.rollback()
    conn.close()


def one(cur, sql, params=None):
    cur.execute(sql, params)
    return cur.fetchone()


@pytest.fixture()
def make_request(db):
    """Створити заявку у статусі «Очікує призначення» з одним вантажним місцем."""
    def factory(cargo_type="GENERAL", qty=4, weight=500, dims=(1.2, 0.8, 1.2), temp=None, adr=None,
                origin="Київ", dest="Львів", hours_from_now=72, window_h=48, equipment=(), stackable=True, fragile=False):
        client = one(db, "SELECT id FROM users WHERE email='client@freight.ua'")["id"]
        o = one(db, "SELECT id FROM cities WHERE name=%s", (origin,))["id"]
        d = one(db, "SELECT id FROM cities WHERE name=%s", (dest,))["id"]
        route = one(db, """INSERT INTO routes (client_id, origin_city_id, origin_address, dest_city_id, dest_address, distance_km)
                           VALUES (%s,%s,'тест ' || gen_random_uuid(),%s,'тест',fn_distance(%s,%s)) RETURNING id""",
                    (client, o, d, o, d))["id"]
        rid = one(db, """INSERT INTO transport_requests (client_id, route_id, pickup_at, deliver_by, created_by)
                         VALUES (%s,%s, now() + make_interval(hours => %s), now() + make_interval(hours => %s), %s) RETURNING id""",
                  (client, route, hours_from_now, hours_from_now + window_h, client))["id"]
        db.execute("""INSERT INTO cargos (request_id, cargo_type_id, description, quantity, unit_weight_kg, length_m, width_m,
                          height_m, temp_min_c, temp_max_c, adr_class, is_stackable, is_fragile)
                      VALUES (%s,(SELECT id FROM cargo_types WHERE code=%s),'тест',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                   (rid, cargo_type, qty, weight, *dims, temp and temp[0], temp and temp[1], adr, stackable and not fragile, fragile))
        for code in equipment:
            db.execute("INSERT INTO request_equipment SELECT %s, id FROM equipment WHERE code=%s", (rid, code))
        db.execute("SELECT fn_change_status(%s,'WAITING',(SELECT id FROM users WHERE email='dispatcher@freight.ua'),'тест')", (rid,))
        return rid
    return factory


@pytest.fixture()
def client():
    os.environ.setdefault("FREIGHT_TESTING", "1")
    from app import app
    app.testing = True
    with app.test_client() as c:
        yield c
