"""Тести бази даних: обмеження цілісності, тригери, движок бізнес-правил, права ролей."""
import re
import psycopg2
import pytest
from conftest import one

DISP = "(SELECT id FROM users WHERE email='dispatcher@freight.ua')"


def matches(db, rid):
    db.execute("SELECT * FROM fn_match_vehicles(%s)", (rid,))
    return db.fetchall()


def suitable(db, rid):
    return [m for m in matches(db, rid) if m["is_suitable"]]


def raises(db, sql, params=None, text=None):
    db.execute("SAVEPOINT t")
    with pytest.raises(psycopg2.Error) as e:
        db.execute(sql, params)
    db.execute("ROLLBACK TO SAVEPOINT t")
    if text:
        assert text in str(e.value), str(e.value)
    return e.value


# ---------- заявки та кінцевий автомат статусів ----------
def test_request_number_is_sequential_per_year(db, make_request):
    a, b = make_request(), make_request()
    na = one(db, "SELECT request_number FROM transport_requests WHERE id=%s", (a,))["request_number"]
    nb = one(db, "SELECT request_number FROM transport_requests WHERE id=%s", (b,))["request_number"]
    assert re.fullmatch(r"ВП-\d{4}-\d{5}", na)
    assert int(nb[-5:]) == int(na[-5:]) + 1


def test_status_history_written_by_trigger(db, make_request):
    rid = make_request()
    db.execute("SELECT s.code FROM status_history h JOIN request_statuses s ON s.id=h.new_status_id WHERE request_id=%s ORDER BY h.id", (rid,))
    assert [r["code"] for r in db.fetchall()] == ["NEW", "WAITING"]


def test_invalid_transition_rejected(db, make_request):
    rid = make_request()
    raises(db, f"SELECT fn_change_status(%s,'DONE',{DISP})", (rid,), "Недопустимий перехід")


def test_assigned_status_requires_assignment(db, make_request):
    rid = make_request()
    raises(db, f"SELECT fn_change_status(%s,'ASSIGNED',{DISP})", (rid,), "без призначеного")


def test_deadline_before_pickup_rejected_by_check(db, make_request):
    rid = make_request()
    raises(db, "UPDATE transport_requests SET deliver_by = pickup_at - interval '1 hour' WHERE id=%s", (rid,), "chk_req_dates")


# ---------- правила підбору ----------
def test_frozen_cargo_only_refrigerators(db, make_request):
    rid = make_request("FOOD_FROZEN", qty=10, weight=600, dims=(1.2, 0.8, 1.6), temp=(-22, -18))
    ok = suitable(db, rid)
    assert ok, "має бути хоча б один рефрижератор"
    assert all("Рефрижератор" in m["type_name"] for m in ok)
    tent = next(m for m in matches(db, rid) if m["body_name"] == "Тентований")
    assert {"BODY", "TEMPERATURE"} <= set(tent["failed_rules"])


def test_conflicting_temperatures_have_no_vehicle(db, make_request):
    rid = make_request("FOOD_COOL", temp=(2, 6))
    db.execute("""INSERT INTO cargos (request_id, cargo_type_id, description, quantity, unit_weight_kg, length_m, width_m, height_m, temp_min_c, temp_max_c)
                  VALUES (%s,(SELECT id FROM cargo_types WHERE code='FOOD_FROZEN'),'морозиво',2,300,1.2,0.8,1.5,-20,-18)""", (rid,))
    assert suitable(db, rid) == []
    assert all("TEMPERATURE" in m["failed_rules"] for m in matches(db, rid))


def test_dimensions_rule_rejects_low_tent_for_excavator(db, make_request):
    rid = make_request("MACHINERY", qty=1, weight=8070, dims=(5.62, 2.36, 2.88), stackable=False)
    tents = [m for m in matches(db, rid) if m["type_name"] == "Тентований 10 т"]
    assert tents and all("DIMENSIONS" in m["failed_rules"] for m in tents)
    assert any(m["body_name"] in ("Бортова платформа", "Низькорамний трал") for m in suitable(db, rid))


def test_floor_rule_counts_stacking(db, make_request):
    # 30 палет 1,2×0,8×0,9: у два яруси займають 15 × 0,96 = 14,4 м² — поміщаються в 10-тонний тент (17,6 м² × 0,95)
    stack = make_request("GENERAL", qty=30, weight=150, dims=(1.2, 0.8, 0.9), stackable=True)
    flat = make_request("GENERAL", qty=30, weight=150, dims=(1.2, 0.8, 0.9), stackable=False)
    t_stack = next(m for m in matches(db, stack) if m["type_name"] == "Тентований 10 т")
    t_flat = next(m for m in matches(db, flat) if m["type_name"] == "Тентований 10 т")
    assert "FLOOR" not in t_stack["failed_rules"]
    assert "FLOOR" in t_flat["failed_rules"]          # без штабелювання — 28,8 м²


def test_adr_rule(db, make_request):
    rid = make_request("DANGEROUS", qty=6, weight=500, adr="3")
    for m in matches(db, rid):
        adr_ok = one(db, """SELECT vt.adr_allowed FROM vehicles v JOIN vehicle_types vt ON vt.id=v.vehicle_type_id
                            WHERE v.id=%s""", (m["vehicle_id"],))["adr_allowed"]
        assert ("ADR" in m["failed_rules"]) == (not adr_ok)


def test_equipment_rule(db, make_request):
    rid = make_request("GENERAL", qty=2, weight=200, equipment=["TAIL_LIFT"])
    for m in suitable(db, rid):
        assert one(db, """SELECT 1 AS x FROM vehicle_equipment ve JOIN equipment e ON e.id=ve.equipment_id
                          WHERE ve.vehicle_id=%s AND e.code='TAIL_LIFT'""", (m["vehicle_id"],))


def test_deadline_rule(db, make_request):
    rid = make_request(origin="Ужгород", dest="Харків", window_h=6)      # ~1200 км за 6 годин неможливо
    ms = matches(db, rid)
    assert suitable(db, rid) == [] and all("DEADLINE" in m["failed_rules"] for m in ms if m["failed_rules"])


def test_trip_hours_include_breaks_and_daily_rest(db):
    short = one(db, "SELECT fn_trip_hours(130, 65) AS h")["h"]       # 2 год кермування + 2 год вантажних робіт
    long_ = one(db, "SELECT fn_trip_hours(1000, 65) AS h")["h"]      # 15,4 год кермування → 11 год відпочинку
    assert float(short) == pytest.approx(4.0, abs=0.01)
    assert float(long_) > 15.4 + 2 + 11


def test_ranking_prefers_cheapest(db, make_request):
    rid = make_request("GENERAL", qty=4, weight=300)
    ok = sorted(suitable(db, rid), key=lambda m: m["rank_no"])
    assert ok[0]["estimated_cost"] == min(m["estimated_cost"] for m in ok)


def test_disabled_rule_is_ignored(db, make_request):
    rid = make_request("FOOD_FROZEN", qty=4, weight=300, temp=(-22, -18))
    before = len(suitable(db, rid))
    db.execute("UPDATE match_rules SET is_enabled = FALSE WHERE code IN ('TEMPERATURE', 'BODY', 'EQUIPMENT')")
    assert len(suitable(db, rid)) > before


# ---------- призначення ----------
def test_auto_assign_sets_status_and_window(db, make_request):
    rid = make_request()
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid,))
    r = one(db, "SELECT s.code FROM transport_requests t JOIN request_statuses s ON s.id=t.status_id WHERE t.id=%s", (rid,))
    a = one(db, "SELECT * FROM assignments WHERE request_id=%s AND is_active", (rid,))
    p = one(db, "SELECT pickup_at FROM transport_requests WHERE id=%s", (rid,))["pickup_at"]
    assert r["code"] == "ASSIGNED"
    assert a["planned_start"] <= p < a["planned_end"]


def test_trigger_rejects_unsuitable_vehicle(db, make_request):
    rid = make_request("FOOD_FROZEN", qty=6, weight=500, temp=(-22, -18))
    tent = next(m for m in matches(db, rid) if m["body_name"] == "Тентований")
    driver = one(db, "SELECT id FROM drivers LIMIT 1")["id"]
    raises(db, f"INSERT INTO assignments (request_id, vehicle_id, driver_id, assigned_by) VALUES (%s,%s,%s,{DISP})",
           (rid, tent["vehicle_id"], driver), "Порушені правила")


def test_driver_without_category_rejected(db, make_request):
    rid = make_request("GENERAL", qty=20, weight=900)            # 18 т — лише сідельні тягачі (CE)
    v = suitable(db, rid)[0]["vehicle_id"]
    driver = one(db, """SELECT d.id FROM drivers d WHERE d.is_active AND NOT EXISTS
                        (SELECT 1 FROM driver_licenses l WHERE l.driver_id=d.id AND l.category_code='CE') LIMIT 1""")["id"]
    raises(db, f"INSERT INTO assignments (request_id, vehicle_id, driver_id, assigned_by) VALUES (%s,%s,%s,{DISP})",
           (rid, v, driver), "категорії")


def test_vehicle_cannot_be_double_booked(db, make_request):
    a = make_request(hours_from_now=400)
    b = make_request(hours_from_now=401)
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (a,))
    va = one(db, "SELECT vehicle_id FROM assignments WHERE request_id=%s AND is_active", (a,))["vehicle_id"]
    m = next(x for x in matches(db, b) if x["vehicle_id"] == va)
    assert "AVAILABILITY" in m["failed_rules"]
    driver = one(db, """SELECT driver_id FROM fn_match_drivers(%s, %s) WHERE is_suitable LIMIT 1""", (b, va))
    if driver:
        raises(db, f"INSERT INTO assignments (request_id, vehicle_id, driver_id, assigned_by) VALUES (%s,%s,%s,{DISP})",
               (b, va, driver["driver_id"]))


def test_exclude_constraint_blocks_overlap_directly(admin_db):
    """Навіть в обхід тригера (ALTER TABLE … DISABLE TRIGGER) перетин вікон блокує EXCLUDE-обмеження."""
    c = admin_db
    a = one(c, "SELECT * FROM assignments WHERE is_active LIMIT 1")
    c.execute("ALTER TABLE assignments DISABLE TRIGGER assignments_before_insert")
    raises(c, """INSERT INTO assignments (request_id, vehicle_id, driver_id, assigned_by, approach_from_city_id, approach_km, planned_start, planned_end)
                 SELECT id, %s, %s, 1, 1, 0, %s, %s FROM transport_requests WHERE id <> %s LIMIT 1""",
           (a["vehicle_id"], a["driver_id"], a["planned_start"], a["planned_end"], a["request_id"]), "excl_vehicle_busy")


def test_cargo_locked_after_assignment(db, make_request):
    rid = make_request()
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid,))
    raises(db, "UPDATE cargos SET quantity = quantity + 1 WHERE request_id=%s", (rid,), "до призначення")


def test_done_adds_mileage_and_cancel_releases(db, make_request):
    rid = make_request()
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid,))
    a = one(db, "SELECT a.*, v.mileage_km FROM assignments a JOIN vehicles v ON v.id=a.vehicle_id WHERE request_id=%s AND is_active", (rid,))
    db.execute(f"SELECT fn_change_status(%s,'IN_TRANSIT',{DISP})", (rid,))
    db.execute(f"SELECT fn_change_status(%s,'DONE',{DISP})", (rid,))
    km = one(db, "SELECT mileage_km FROM vehicles WHERE id=%s", (a["vehicle_id"],))["mileage_km"]
    dist = one(db, "SELECT distance_km FROM transport_requests t JOIN routes r ON r.id=t.route_id WHERE t.id=%s", (rid,))["distance_km"]
    assert km == a["mileage_km"] + int(a["approach_km"] + dist)

    rid2 = make_request()
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid2,))
    db.execute(f"SELECT fn_change_status(%s,'CANCELLED',{DISP},'тест')", (rid2,))
    assert one(db, "SELECT COUNT(*) AS n FROM assignments WHERE request_id=%s AND is_active", (rid2,))["n"] == 0


def test_vehicle_location_follows_trips(db, make_request):
    rid = make_request(origin="Київ", dest="Луцьк", hours_from_now=600)
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid,))
    a = one(db, "SELECT vehicle_id, planned_end FROM assignments WHERE request_id=%s AND is_active", (rid,))
    loc = one(db, "SELECT c.name FROM cities c WHERE c.id = fn_vehicle_location(%s, %s + interval '1 hour')",
              (a["vehicle_id"], a["planned_end"]))["name"]
    assert loc == "Луцьк"


# ---------- обмеження довідників ----------
@pytest.mark.parametrize("plate", ["AA1234BB", "АА12ВВ", "ЯЯ1234ВВ"])
def test_plate_format(db, plate):
    raises(db, """INSERT INTO vehicles (plate_number, vehicle_type_id, brand_model, manufacture_year, base_city_id)
                  VALUES (%s, 1, 'x', 2020, 1)""", (plate,), "chk_vehicle_plate")


def test_phone_format(db):
    raises(db, """INSERT INTO drivers (full_name, phone, license_number, license_valid_until)
                  VALUES ('Тест', '0671234567', 'ВХС000111', '2030-01-01')""", None, "chk_driver_phone")


def test_fragile_cannot_be_stacked(db, make_request):
    rid = make_request()
    raises(db, "UPDATE cargos SET is_fragile = TRUE, is_stackable = TRUE WHERE request_id=%s", (rid,), "chk_cargo_fragile")


# ---------- права ролі застосунку ----------
@pytest.mark.parametrize("sql", [
    "DELETE FROM status_history",
    "UPDATE status_history SET comment = 'x'",
    "UPDATE match_rules SET name = 'x'",
    "CREATE TABLE hack (id int)",
    "DROP TABLE cargos",
])
def test_app_role_privileges(db, sql):
    e = raises(db, sql)
    assert isinstance(e, (psycopg2.errors.InsufficientPrivilege,)), type(e)


# ---------- завантаженість автопарку (діаграма Ганта) ----------
def test_fleet_load_counts_busy_hours_and_free_window(db, make_request):
    rid = make_request(hours_from_now=900)
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid,))
    a = one(db, "SELECT vehicle_id, planned_start, planned_end FROM assignments WHERE request_id=%s AND is_active", (rid,))
    # вікно: доба до рейсу + рейс + доба після, інших рейсів у машини там немає
    w = one(db, """SELECT * FROM fn_fleet_load(%(s)s - interval '1 day', %(e)s + interval '1 day') WHERE vehicle_id = %(v)s""",
            {"s": a["planned_start"], "e": a["planned_end"], "v": a["vehicle_id"]})
    trip_h = (a["planned_end"] - a["planned_start"]).total_seconds() / 3600
    assert w["trips"] == 1
    assert abs(float(w["busy_hours"]) - trip_h) < 0.11
    assert abs(float(w["available_hours"]) - (trip_h + 48)) < 0.11
    assert float(w["longest_free_h"]) == pytest.approx(24, abs=0.11)
    assert 0 < float(w["utilization_pct"]) < 100


def test_fleet_load_clips_to_window_and_skips_maintenance(db, make_request):
    rid = make_request(hours_from_now=900)
    db.execute(f"SELECT fn_auto_assign(%s, {DISP})", (rid,))
    a = one(db, "SELECT vehicle_id, planned_start, planned_end FROM assignments WHERE request_id=%s AND is_active", (rid,))
    mid = a["planned_start"] + (a["planned_end"] - a["planned_start"]) / 2
    w = one(db, "SELECT * FROM fn_fleet_load(%s, %s) WHERE vehicle_id=%s", (a["planned_start"], mid, a["vehicle_id"]))
    assert float(w["utilization_pct"]) == 100.0 and w["longest_free_h"] is None
    m = one(db, "SELECT l.* FROM fn_fleet_load(now(), now() + interval '1 day') l JOIN vehicles v ON v.id=l.vehicle_id WHERE v.status='maintenance' LIMIT 1")
    assert m["available_hours"] == 0 and m["utilization_pct"] is None
