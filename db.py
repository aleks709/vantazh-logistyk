"""db.py — робота з PostgreSQL через psycopg2 (чисті SQL-запити, без ORM)."""
import psycopg2
import psycopg2.errors
import psycopg2.extras
import psycopg2.pool
from flask import g

import config

_pool = None


def pool():
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.ThreadedConnectionPool(1, 12, config.app_dsn())
    return _pool


_tz = None


def timezone_name(cur):
    """Europe/Kyiv; у старих базах часових поясів — Europe/Kiev. Визначається один раз."""
    global _tz
    if _tz is None:
        cur.execute("""SELECT COALESCE((SELECT name FROM pg_timezone_names WHERE name IN ('Europe/Kyiv', 'Europe/Kiev')
                                        ORDER BY name DESC LIMIT 1), 'UTC')""")
        _tz = cur.fetchone()[0]
    return _tz


def get_conn():
    """Одне з’єднання на HTTP-запит; транзакція фіксується в close_conn().
    Обірвані з’єднання (перезапуск сервера БД, перестворення бази) відкидаються,
    і з пулу береться нове — сайт не потребує перезапуску."""
    if "db" not in g:
        uid = g.get("user_id")
        for attempt in range(5):
            conn = pool().getconn()
            try:
                if conn.closed:
                    raise psycopg2.InterfaceError("connection already closed")
                conn.autocommit = False
                with conn.cursor() as cur:
                    # ідентифікатор користувача застосунку бачать тригери (журнал статусів)
                    cur.execute("SELECT set_config('app.user_id', %s, FALSE), set_config('TimeZone', %s, FALSE)",
                                (str(uid) if uid else "", timezone_name(cur)))
                g.db = conn
                break
            except (psycopg2.OperationalError, psycopg2.InterfaceError):
                pool().putconn(conn, close=True)
                if attempt == 4:
                    raise
    return g.db


def close_conn(exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        broken = False
        try:
            if exc is None:
                conn.commit()
            else:
                conn.rollback()
        except psycopg2.Error:
            broken = True
        pool().putconn(conn, close=broken or bool(conn.closed))


def query(sql, params=None, one=False):
    with get_conn().cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        rows = cur.fetchall() if cur.description else []
    return (rows[0] if rows else None) if one else rows


def scalar(sql, params=None):
    with get_conn().cursor() as cur:
        cur.execute(sql, params)
        row = cur.fetchone()
    return row[0] if row else None


def execute(sql, params=None, returning=False):
    with get_conn().cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql, params)
        return cur.fetchone() if returning else cur.rowcount


def savepoint_run(fn):
    """Виконати fn() у точці збереження; при помилці БД — відкотити лише її і повернути текст помилки."""
    conn = get_conn()
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT sp")
    try:
        result = fn()
        with conn.cursor() as cur:
            cur.execute("RELEASE SAVEPOINT sp")
        return result, None
    except psycopg2.Error as e:
        with conn.cursor() as cur:
            cur.execute("ROLLBACK TO SAVEPOINT sp")
        return None, db_error_text(e)


CONSTRAINT_MESSAGES = {
    "excl_vehicle_busy": "Транспортний засіб уже зайнятий у цей час",
    "excl_driver_busy": "Водій уже зайнятий у цей час",
    "excl_driver_absence": "Період недоступності перетинається з уже внесеним",
    "users_email_key": "Користувач з таким e-mail уже існує",
    "vehicles_plate_number_key": "ТЗ з таким держномером уже існує",
    "vehicles_vin_key": "ТЗ з таким VIN уже існує",
    "drivers_license_number_key": "Водій з таким номером посвідчення вже існує",
    "drivers_phone_key": "Водій з таким телефоном уже існує",
    "chk_vehicle_plate": "Держномер має формат АА1234ВВ: літери А, В, Е, І, К, М, Н, О, Р, С, Т, Х",
    "chk_vehicle_vin": "VIN — 17 латинських літер і цифр (без I, O, Q)",
    "chk_req_dates": "Строк доставки має бути пізніше часу подачі",
    "chk_cargo_temp": "Температурний діапазон вантажу задано некоректно",
    "chk_cargo_fragile": "Крихкий вантаж не можна штабелювати",
    "chk_vt_temp": "Для рефрижератора вкажіть мін. і макс. температуру; для інших — залиште порожнім",
    "chk_users_email": "Некоректний e-mail",
    "chk_users_phone": "Телефон у форматі +380 67 123 45 67",
    "chk_driver_phone": "Телефон у форматі +380 67 123 45 67",
    "chk_driver_license": "Номер посвідчення: 3 літери і 6 цифр, напр. ВХС123456",
    "chk_vehicle_year": "Некоректний рік випуску",
    "planning_params_check": "Значення нормативу поза допустимими межами",
}


def db_error_text(e):
    diag = getattr(e, "diag", None)
    name = getattr(diag, "constraint_name", None)
    if name and name in CONSTRAINT_MESSAGES:
        return CONSTRAINT_MESSAGES[name]
    if isinstance(e, psycopg2.errors.ForeignKeyViolation):
        return "Запис використовується в інших таблицях, тому його не можна видалити"
    if isinstance(e, psycopg2.errors.InvalidDatetimeFormat) or isinstance(e, psycopg2.errors.InvalidTextRepresentation):
        return "Перевірте формат введених даних"
    return getattr(diag, "message_primary", None) or str(e)
