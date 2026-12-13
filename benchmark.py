"""
benchmark.py — практична перевірка алгоритму підбору транспортного засобу.

Частина 1. Швидкодія трьох реалізацій ОДНАКОВОГО набору з 11 правил:
  A.  Множинний (set-based) SQL у СКБД: fn_match_vehicles — обраний у проєкті;
      A′ — лише перевірка правил (fn_evaluate_rules) без ранжування і форматування.
  B.  Процедурний цикл: окремий запит до БД для кожного ТЗ.
  C.  Перевірка в застосунку: усі дані завантажуються в Python, правила — у циклі.
  Автопарк штучно збільшується до 100…20 000 ТЗ у транзакції, яку потім відкочено.
  Для кожного способу рахуються також кількість звернень до БД і обсяг переданих даних,
  з яких оцінюється час для СКБД на окремому сервері (затримка 1 мс, канал 100 Мбіт/с).

Частина 2. Якість вибору на 300 випадкових заявках (автопарк і зайнятість — реальні):
  обрана стратегія «мінімальна вартість подачі й рейсу», «найдешевший тариф без урахування подачі»,
  «перший придатний» і «найбільший ТЗ».
Запуск: python3 benchmark.py   (результати — у benchmark_results.json)
"""
import json
import math
import os
import pickle
import random
import statistics
import sys
import time
from datetime import timedelta
import psycopg2
import psycopg2.extras

import config
import migrate

SIZES = [100, 1000, 5000, 20000]
REPEAT = 5
RTT_S, BANDWIDTH_BPS = 0.001, 100e6 / 8


def timed(fn, repeat=REPEAT):
    res, ts = None, []
    for _ in range(repeat):
        t0 = time.perf_counter()
        res = fn()
        ts.append((time.perf_counter() - t0) * 1000)
    return statistics.median(ts), res


class Meter:
    """Курсор-обгортка: рахує звернення до БД і байти результатів."""
    def __init__(self, cur):
        self.cur, self.calls, self.bytes = cur, 0, 0

    def q(self, sql, params=None):
        self.cur.execute(sql, params)
        rows = self.cur.fetchall()
        self.calls += 1
        self.bytes += len(pickle.dumps([tuple(r.values()) if isinstance(r, dict) else r for r in rows]))
        return rows


# ---------------------------------------------------------------------
# Реалізація C: ті самі правила мовою Python
# ---------------------------------------------------------------------
def python_match(m, rid):
    P = {r["code"]: float(r["value"]) for r in m.q("SELECT code, value FROM planning_params")}
    req = m.q("SELECT * FROM v_request_requirements WHERE request_id=%s", (rid,))[0]
    cargos = m.q("SELECT * FROM cargos WHERE request_id=%s", (rid,))
    req_eq = {r["equipment_id"] for r in m.q("SELECT equipment_id FROM request_equipment WHERE request_id=%s", (rid,))}
    types = {t["id"]: t for t in m.q("SELECT * FROM vehicle_types")}
    vehicles = m.q("SELECT id, vehicle_type_id, status, base_city_id FROM vehicles WHERE status <> 'decommissioned'")
    veq = {}
    for r in m.q("SELECT vehicle_id, equipment_id FROM vehicle_equipment"):
        veq.setdefault(r["vehicle_id"], set()).add(r["equipment_id"])
    compat = {(r["body_type_id"], r["cargo_type_id"]) for r in m.q("SELECT body_type_id, cargo_type_id FROM body_cargo_compatibility")}
    dist = {}
    for r in m.q("SELECT city_a, city_b, km FROM city_distances"):
        dist[(r["city_a"], r["city_b"])] = dist[(r["city_b"], r["city_a"])] = float(r["km"])
    busy = {}
    for a in m.q("""SELECT a.vehicle_id, a.planned_start, a.planned_end, rt.dest_city_id FROM assignments a
                    JOIN transport_requests r ON r.id = a.request_id JOIN routes rt ON rt.id = r.route_id
                    WHERE a.is_active AND a.request_id <> %s""", (rid,)):
        busy.setdefault(a["vehicle_id"], []).append(a)
    enabled = {r["code"] for r in m.q("SELECT code FROM match_rules WHERE is_enabled")}

    def km(a, b):
        return P["LOCAL_TRIP_KM"] if a == b else dist[(a, b)]

    def trip_h(distance, speed):
        d = distance / speed
        rests = max(math.ceil(d / P["MAX_DAILY_DRIVING_H"]) - 1, 0)
        stops = max(math.ceil(d / P["MAX_CONTINUOUS_DRIVING_H"]) - 1, 0)
        return round(P["LOADING_H"] + d + (stops - rests) * P["BREAK_MIN"] / 60 + rests * P["DAILY_REST_H"] + P["UNLOADING_H"], 2)

    W, V, D = float(req["total_weight_kg"]), float(req["total_volume_m3"]), float(req["distance_km"])
    type_res = {}
    for t in types.values():
        L, Wd, H = float(t["inner_length_m"]), float(t["inner_width_m"]), float(t["inner_height_m"])
        floor = 0.0
        dims = body = True
        for c in cargos:
            l, w, h = float(c["length_m"]), float(c["width_m"]), float(c["height_m"])
            layers = 1 if not c["is_stackable"] else max(1, min(c["max_stack_layers"], math.floor(H / h)))
            floor += math.ceil(c["quantity"] / layers) * l * w
            dims &= max(l, w) <= max(L, Wd) and min(l, w) <= min(L, Wd) and h <= H
            body &= (t["body_type_id"], c["cargo_type_id"]) in compat
        if not req["needs_temp"]:
            temp = True
        elif req["temp_low_c"] is not None and req["temp_low_c"] > req["temp_high_c"]:
            temp = False
        elif not t["is_refrigerated"]:
            temp = False
        elif req["temp_low_c"] is None:
            temp = True
        else:
            temp = t["temp_min_c"] <= req["temp_high_c"] and t["temp_max_c"] >= req["temp_low_c"]
        th = trip_h(D, float(t["avg_speed_kmh"]))
        type_res[t["id"]] = dict(th=th, rules={
            "CAPACITY": float(t["max_weight_kg"]) >= W, "VOLUME": float(t["max_volume_m3"]) >= V,
            "FLOOR": floor <= L * Wd * P["FLOOR_FILL_FACTOR"], "DIMENSIONS": dims, "BODY": body, "TEMPERATURE": temp,
            "ADR": (not req["needs_adr"]) or t["adr_allowed"],
            "DEADLINE": req["pickup_at"] + timedelta(seconds=th * 3600) <= req["deliver_by"]})
    out = []
    for v in vehicles:
        t, tr = types[v["vehicle_type_id"]], type_res[v["vehicle_type_id"]]
        prev = [a for a in busy.get(v["id"], []) if a["planned_end"] <= req["pickup_at"]]
        loc = max(prev, key=lambda a: a["planned_end"])["dest_city_id"] if prev else v["base_city_id"]
        ak = km(loc, req["origin_city_id"])
        start = req["pickup_at"] - timedelta(seconds=ak / float(t["avg_speed_kmh"]) * 3600)
        end = req["pickup_at"] + timedelta(seconds=tr["th"] * 3600)
        rules = dict(tr["rules"], STATUS=v["status"] == "active", EQUIPMENT=req_eq <= veq.get(v["id"], set()),
                     AVAILABILITY=not any(a["planned_start"] < end and start < a["planned_end"] for a in busy.get(v["id"], [])))
        if all(ok for code, ok in rules.items() if code in enabled):
            out.append(((D + ak) * float(t["cost_per_km"]), -W / float(t["max_weight_kg"]), v["id"]))
    out.sort()
    return [x[2] for x in out]


def part1(conn):
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    # типова заявка без особливих вимог: генеральний вантаж, без обладнання, температури і ADR
    cur.execute("""SELECT r.id FROM v_requests_full r WHERE r.status_code IN ('WAITING','NEW')
                   AND cardinality(r.required_equipment) = 0 AND NOT r.needs_temp AND NOT r.needs_adr
                   ORDER BY r.total_weight_kg LIMIT 1""")
    rid = cur.fetchone()["id"]
    cur.execute("SELECT id FROM vehicle_types"); types = [r["id"] for r in cur.fetchall()]
    cur.execute("SELECT id FROM cities"); cities = [r["id"] for r in cur.fetchall()]
    letters = "АВЕІКМНОРСТХ"
    rnd = random.Random(1)
    results = []
    for size in SIZES:
        cur.execute("SELECT COUNT(*) AS n FROM vehicles"); have = cur.fetchone()["n"]
        rows = [(f"{letters[i % 12]}{letters[(i // 12) % 12]}{i % 10000:04d}{letters[(i // 144) % 12]}{letters[(i // 1728) % 12]}",
                 rnd.choice(types), "Synthetic", 2021, rnd.choice(cities)) for i in range(have, size)]
        psycopg2.extras.execute_values(cur, """INSERT INTO vehicles (plate_number, vehicle_type_id, brand_model, manufacture_year, base_city_id)
                                               VALUES %s ON CONFLICT (plate_number) DO NOTHING""", rows, page_size=2000)
        cur.execute("ANALYZE vehicles")
        mA, mA2, mB, mC = Meter(cur), Meter(cur), Meter(cur), Meter(cur)

        def a():
            return [r["vehicle_id"] for r in mA.q("SELECT vehicle_id FROM fn_match_vehicles(%s) WHERE is_suitable ORDER BY rank_no", (rid,))]

        def a2():
            return mA2.q("""SELECT COUNT(*) AS n FROM fn_evaluate_rules(%s) WHERE r_status AND r_capacity AND r_volume AND r_floor
                            AND r_dimensions AND r_body AND r_temperature AND r_adr AND r_deadline AND r_equipment AND r_available""", (rid,))[0]["n"]

        def b():
            ok = 0
            for v in mB.q("SELECT id FROM vehicles WHERE status <> 'decommissioned'"):
                r = mB.q("SELECT * FROM fn_evaluate_rules(%s, %s)", (rid, v["id"]))[0]
                ok += all(r[k] for k in r if k.startswith("r_"))
            return ok

        def c():
            return python_match(mC, rid)

        ta, ra = timed(a); ta2, ra2 = timed(a2); tc, rc = timed(c)
        tb, rb = timed(b, repeat=1 if size > 1000 else 3)
        assert len(ra) == len(rc) == rb == ra2, (len(ra), len(rc), rb, ra2)   # усі способи — однаковий результат
        assert ra[:1] == rc[:1], (ra[:3], rc[:3])                               # і однаковий найкращий ТЗ

        def remote(ms, meter, reps):
            calls, size_b = meter.calls / reps, meter.bytes / reps
            return round(ms + (calls * RTT_S + size_b / BANDWIDTH_BPS) * 1000, 1), round(calls), round(size_b / 1024, 1)
        rA = remote(ta, mA, REPEAT); rB = remote(tb, mB, 1 if size > 1000 else 3); rC = remote(tc, mC, REPEAT)
        results.append(dict(fleet=size, suitable=len(ra), match_ms=round(ta, 1), eval_ms=round(ta2, 1),
                            loop_ms=round(tb, 1), python_ms=round(tc, 1),
                            remote_match_ms=rA[0], remote_loop_ms=rB[0], remote_python_ms=rC[0],
                            calls_match=rA[1], calls_loop=rB[1], calls_python=rC[1],
                            kb_match=rA[2], kb_loop=rB[2], kb_python=rC[2]))
        r = results[-1]
        print(f"  ТЗ {size:>6} | придатних {len(ra):>5} | A {ta:7.1f} мс (A′ {ta2:6.1f}) | B {tb:9.1f} мс | C {tc:7.1f} мс "
              f"|| окремий сервер: A {r['remote_match_ms']:7.1f}  B {r['remote_loop_ms']:9.1f}  C {r['remote_python_ms']:7.1f} мс "
              f"| дані A {r['kb_match']} КБ, C {r['kb_python']} КБ")
    conn.rollback()
    return results


def part2(conn):
    rnd = random.Random(7)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    cur.execute("SELECT set_config('app.user_id','1',TRUE)")
    cur.execute("SELECT city_a, city_b, km FROM city_distances WHERE NOT is_estimated"); pairs = cur.fetchall()
    cur.execute("SELECT id, code FROM cargo_types"); ct = {r["code"]: r["id"] for r in cur.fetchall()}
    cur.execute("SELECT id FROM users WHERE email='client@freight.ua'"); client = cur.fetchone()["id"]
    kinds = [("GENERAL", (1, 33), (100, 650), (1.2, 0.8, 1.5), None), ("FOOD_COOL", (1, 26), (200, 700), (1.2, 0.8, 1.6), (2, 6)),
             ("FOOD_FROZEN", (1, 22), (300, 800), (1.2, 0.8, 1.6), (-20, -18)), ("BUILDING", (1, 18), (500, 1100), (1.0, 1.0, 1.0), None),
             ("FURNITURE", (2, 14), (30, 120), (2.0, 0.9, 0.8), None)]
    stats = {k: [] for k in ("best", "tariff", "first", "biggest")}
    for i in range(300):
        p = rnd.choice(pairs)
        a, b = (p["city_a"], p["city_b"]) if rnd.random() < .5 else (p["city_b"], p["city_a"])
        cur.execute("""INSERT INTO routes (client_id, origin_city_id, origin_address, dest_city_id, dest_address, distance_km)
                       VALUES (%s,%s,%s,%s,'Тест',%s) RETURNING id""", (client, a, f"Бенчмарк {i}", b, p["km"]))
        route = cur.fetchone()["id"]
        cur.execute("""INSERT INTO transport_requests (client_id, route_id, pickup_at, deliver_by, created_by)
                       VALUES (%s,%s, now() + make_interval(hours => %s), now() + make_interval(hours => %s), %s) RETURNING id""",
                    (client, route, 30 + i * 7, 30 + i * 7 + 72, client))
        rid = cur.fetchone()["id"]
        code, q, w, (L, W, H), t = rnd.choice(kinds)
        cur.execute("""INSERT INTO cargos (request_id, cargo_type_id, description, quantity, unit_weight_kg, length_m, width_m,
                       height_m, temp_min_c, temp_max_c) VALUES (%s,%s,'Тест',%s,%s,%s,%s,%s,%s,%s)""",
                    (rid, ct[code], rnd.randint(*q), rnd.randint(*w), L, W, H, t and t[0], t and t[1]))
        cur.execute("""SELECT m.*, vt.cost_per_km FROM fn_match_vehicles(%s) m JOIN vehicles v ON v.id = m.vehicle_id
                       JOIN vehicle_types vt ON vt.id = v.vehicle_type_id WHERE m.is_suitable""", (rid,))
        ms = cur.fetchall()
        if not ms:
            continue
        pick = {"best": min(ms, key=lambda x: x["rank_no"]),
                "tariff": min(ms, key=lambda x: (x["route_cost"], x["vehicle_id"])),
                "first": min(ms, key=lambda x: x["vehicle_id"]),
                "biggest": max(ms, key=lambda x: (x["max_weight_kg"], -x["vehicle_id"]))}
        for k, x in pick.items():
            stats[k].append((float(x["estimated_cost"]), float(x["weight_util_pct"]), float(x["approach_km"])))
    conn.rollback()
    names = {"best": "Мінімальна вартість подачі й рейсу (обрана)", "tariff": "Найдешевший тариф без урахування подачі",
             "first": "Перший придатний (First-Fit)", "biggest": "Найбільший ТЗ (Largest-First)"}
    base = statistics.mean(c for c, _, _ in stats["best"])
    out = []
    for k in names:
        cost = statistics.mean(c for c, _, _ in stats[k])
        out.append(dict(strategy=names[k], avg_cost=round(cost, 2), avg_util=round(statistics.mean(u for _, u, _ in stats[k]), 1),
                        avg_approach_km=round(statistics.mean(a for _, _, a in stats[k]), 1),
                        overpay_pct=round(100 * (cost - base) / base, 1)))
        o = out[-1]
        print(f"  {names[k]:<46} {o['avg_cost']:>10.2f} ₴ | завантаження {o['avg_util']:5.1f}% | подача {o['avg_approach_km']:6.1f} км | переплата {o['overpay_pct']:5.1f}%")
    return out, len(stats["best"])


if __name__ == "__main__":
    params = migrate.server_params(config.get("DB_NAME"))
    conn = psycopg2.connect(**params)
    cur = conn.cursor()
    cur.execute(f"SET ROLE {config.get('DB_OWNER')}")
    conn.commit()
    print("Частина 1. Швидкодія (медіана, мс)")
    p1 = part1(conn)
    print("\nЧастина 2. Якість вибору")
    p2, n = part2(conn)
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "benchmark_results.json"), "w", encoding="utf-8") as f:
        json.dump(dict(speed=p1, quality=p2, requests=n, rtt_ms=RTT_S * 1000, bandwidth_mbit=BANDWIDTH_BPS * 8 / 1e6), f,
                  ensure_ascii=False, indent=2, default=str)
    conn.close()
    print(f"\nЗаявок у частині 2: {n}. Результати збережено в benchmark_results.json")
