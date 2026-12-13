"""
app.py — вебзастосунок «ВантажЛогістик»: управління вантажними перевезеннями.
Flask + PostgreSQL. Бізнес-логіка підбору ТЗ і цілісність даних реалізовані в БД
(fn_match_vehicles / fn_match_drivers / fn_auto_assign, тригери, обмеження CHECK / EXCLUDE).
"""
import math
import secrets
import time
from collections import defaultdict, OrderedDict
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (Flask, render_template, request, redirect, url_for, flash, session, g, abort,
                   jsonify, send_from_directory)
from werkzeug.security import generate_password_hash, check_password_hash

import config
from db import query, scalar, execute, savepoint_run, close_conn

config.ensure_env_file()
app = Flask(__name__)
app.config.update(
    SECRET_KEY=config.get("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)
app.teardown_appcontext(close_conn)

PER_PAGE = 25
DRIVER_RULES = {
    "INACTIVE": "Водій неактивний",
    "LICENSE": "Немає потрібної категорії",
    "LICENSE_EXPIRED": "Посвідчення спливає до кінця рейсу",
    "ADR_CERT": "Немає чинного ADR-свідоцтва",
    "UNAVAILABLE": "Відпустка / лікарняний",
    "BUSY": "Зайнятий іншим рейсом",
    "REST": "Не встигає відпочити між рейсами",
}
VEHICLE_STATUS = {"active": "Активний", "maintenance": "На ремонті", "decommissioned": "Списаний"}
DRIVER_STATE = OrderedDict([("free", "Вільні"), ("busy", "У рейсі"), ("absent", "Відсутні"), ("inactive", "Не працюють")])
MONTHS = ["січ", "лют", "бер", "кві", "тра", "чер", "лип", "сер", "вер", "жов", "лис", "гру"]


# ---------------------------------------------------------------------
# Безпека: CSRF, обмеження спроб входу, заголовки
# ---------------------------------------------------------------------
def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(32)
    return session["csrf"]


@app.before_request
def csrf_protect():
    if request.method == "POST":
        sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token")
        if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
            abort(400, "Форма застаріла або надіслана з іншого сайту. Оновіть сторінку і спробуйте ще раз.")


_login_failures = defaultdict(list)
LOGIN_LIMIT, LOGIN_WINDOW = 5, 600


def login_blocked(key):
    now = time.time()
    _login_failures[key] = [t for t in _login_failures[key] if now - t < LOGIN_WINDOW]
    return len(_login_failures[key]) >= LOGIN_LIMIT


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Content-Security-Policy",
                            "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
                            "script-src 'self'; font-src 'self'; frame-ancestors 'none'")
    return resp


# ---------------------------------------------------------------------
# Автентифікація і права доступу
# ---------------------------------------------------------------------
@app.before_request
def load_user():
    g.user = None
    g.user_id = session.get("user_id")
    if g.user_id and request.endpoint not in ("static", "manifest", "service_worker", "tracking"):
        g.user = query("""SELECT u.*, r.code AS role, r.name AS role_name FROM users u JOIN roles r ON r.id = u.role_id
                          WHERE u.id = %s AND u.is_active""", (g.user_id,), one=True)
        if not g.user:
            session.clear()
            g.user_id = None


def login_required(view):
    @wraps(view)
    def wrapped(*a, **kw):
        if not g.user:
            return redirect(url_for("login", next=request.path))
        return view(*a, **kw)
    return wrapped


def roles_required(*roles):
    def deco(view):
        @wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if g.user["role"] not in roles:
                abort(403)
            return view(*a, **kw)
        return wrapped
    return deco


def is_staff():
    return bool(g.user) and g.user["role"] in ("admin", "dispatcher")


# ---------------------------------------------------------------------
# Шаблонні помічники
# ---------------------------------------------------------------------
@app.context_processor
def inject_helpers():
    return dict(is_staff=is_staff, csrf_token=csrf_token, VEHICLE_STATUS=VEHICLE_STATUS,
                DRIVER_RULES=DRIVER_RULES, DRIVER_STATE=DRIVER_STATE, now=datetime.now().astimezone())


@app.template_filter("num")
def fmt_num(v, digits=0):
    if v is None:
        return "—"
    return f"{float(v):,.{digits}f}".replace(",", " ").replace(".", ",")


@app.template_filter("dt")
def fmt_dt(v):
    if v is None:
        return "—"
    if isinstance(v, datetime):
        return v.strftime("%d.%m.%Y %H:%M")
    return v.strftime("%d.%m.%Y")


@app.template_filter("dshort")
def fmt_dshort(v):
    if v is None:
        return "—"
    d = v.date() if isinstance(v, datetime) else v
    s = f"{d.day} {MONTHS[d.month - 1]}"
    if d.year != date.today().year:
        s += f" {d.year}"
    return s + (v.strftime(", %H:%M") if isinstance(v, datetime) else "")


@app.template_filter("hm")
def fmt_hm(v):
    return v.strftime("%H:%M") if v else "—"


@app.template_filter("dur")
def fmt_duration(td):
    if td is None:
        return "—"
    h = td.total_seconds() / 3600
    return f"{int(h // 24)} д {int(h % 24)} год" if h >= 24 else f"{int(h)} год {int(round(h % 1 * 60))} хв"


@app.template_filter("initials")
def initials(name):
    parts = (name or "").split()
    return (parts[1][:1] + parts[0][:1]) if len(parts) > 1 else (name or "?")[:2]


@app.template_filter("short_name")
def short_name(name):
    p = (name or "").split()
    return f"{p[0]} {p[1][0]}. {p[2][0]}." if len(p) == 3 else name


def to_local_input(v):
    return v.strftime("%Y-%m-%dT%H:%M") if v else ""


app.jinja_env.globals["to_local_input"] = to_local_input


def pagination(total, page):
    pages = max(1, math.ceil(total / PER_PAGE))
    page = min(max(1, page), pages)
    return dict(page=page, pages=pages, total=total, offset=(page - 1) * PER_PAGE)


def url_with(**kw):
    args = request.args.to_dict()
    args.update({k: v for k, v in kw.items()})
    return url_for(request.endpoint, **request.view_args, **{k: v for k, v in args.items() if v not in (None, "")})


app.jinja_env.globals["url_with"] = url_with


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", code=400, message=getattr(e, "description", "Некоректний запит")), 400


@app.errorhandler(403)
def forbidden(e):
    return render_template("error.html", code=403, message="Цей розділ недоступний для вашої ролі"), 403


@app.errorhandler(404)
def not_found(e):
    return render_template("error.html", code=404, message="Такої сторінки немає"), 404


# ---------------------------------------------------------------------
# PWA
# ---------------------------------------------------------------------
@app.route("/manifest.webmanifest")
def manifest():
    return send_from_directory(app.static_folder, "manifest.webmanifest", mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(app.static_folder, "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    return resp


# ---------------------------------------------------------------------
# Вхід, реєстрація
# ---------------------------------------------------------------------
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        key = f"{request.remote_addr}|{email}"
        if login_blocked(key):
            flash("Забагато невдалих спроб. Спробуйте через 10 хвилин.", "error")
            return render_template("login.html"), 429
        u = query("SELECT * FROM users WHERE lower(email) = %s AND is_active", (email,), one=True)
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            _login_failures.pop(key, None)
            session.clear()
            session.permanent = True
            session["user_id"] = u["id"]
            g.user_id = u["id"]
            execute("UPDATE users SET last_login_at = now() WHERE id = %s", (u["id"],))
            nxt = request.args.get("next") or ""
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard"))
        _login_failures[key].append(time.time())
        flash("Невірний e-mail або пароль", "error")
    return render_template("login.html")


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        f = request.form
        if len(f.get("password", "")) < 8:
            flash("Пароль має містити щонайменше 8 символів", "error")
        elif f["password"] != f.get("password2"):
            flash("Паролі не збігаються", "error")
        else:
            row, err = savepoint_run(lambda: execute(
                """INSERT INTO users (email, password_hash, full_name, phone, company, role_id)
                   VALUES (lower(%s), %s, %s, NULLIF(%s,''), NULLIF(%s,''), (SELECT id FROM roles WHERE code='client'))
                   RETURNING id""",
                (f["email"].strip(), generate_password_hash(f["password"]), f["full_name"].strip(),
                 f.get("phone", "").strip(), f.get("company", "").strip()), returning=True))
            if err:
                flash(err, "error")
            else:
                session.clear()
                session["user_id"] = row["id"]
                flash("Обліковий запис створено. Тепер можна оформити першу заявку.", "ok")
                return redirect(url_for("request_new"))
    return render_template("register.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------------
# Огляд
# ---------------------------------------------------------------------
@app.route("/")
@login_required
def dashboard():
    p = {"uid": g.user_id}
    own = "" if is_staff() else "AND r.client_id = %(uid)s"
    summary = query(f"""SELECT s.code, s.name, COUNT(r.id) AS cnt FROM request_statuses s
                        LEFT JOIN transport_requests r ON r.status_id = s.id {own}
                        GROUP BY s.id ORDER BY s.sort_order""", p)
    upcoming = query(f"""SELECT * FROM v_requests_full r WHERE status_code IN ('NEW','WAITING','ASSIGNED','IN_TRANSIT') {own}
                         ORDER BY CASE status_code WHEN 'IN_TRANSIT' THEN 0 ELSE 1 END, pickup_at LIMIT 8""", p)
    ctx = dict(summary={s["code"]: s for s in summary}, upcoming=upcoming)
    if is_staff():
        months = query("SELECT * FROM v_monthly_stats ORDER BY month DESC LIMIT 5")[::-1]
        ctx["months"] = months
        ctx["kpi"] = months[-1] if months else None
        ctx["kpi_prev"] = months[-2] if len(months) > 1 else None
        ctx["fleet"] = query("""SELECT COUNT(*) FILTER (WHERE status='active') AS active,
                                       COUNT(*) FILTER (WHERE status='maintenance') AS repair,
                                       COUNT(*) FILTER (WHERE busy_now_with IS NOT NULL) AS busy
                                FROM v_vehicles_full WHERE status <> 'decommissioned'""", one=True)
        ctx["drivers"] = {r["state"]: r["cnt"] for r in query("SELECT state, COUNT(*) cnt FROM v_drivers_full GROUP BY state")}
        ctx["attention"] = query("""
            SELECT 'request' AS kind, id, request_number AS title, 'Подача ' || to_char(pickup_at, 'DD.MM HH24:MI') || ', ресурси не призначено' AS note
              FROM v_requests_full WHERE status_code IN ('NEW','WAITING') AND pickup_at < now() + interval '3 days'
            UNION ALL
            SELECT 'driver', id, full_name, 'Посвідчення дійсне до ' || to_char(license_valid_until, 'DD.MM.YYYY')
              FROM drivers WHERE is_active AND license_valid_until < CURRENT_DATE + 30
            UNION ALL
            SELECT 'vehicle', id, plate_number, 'На ремонті: ' || COALESCE(notes, '')
              FROM vehicles WHERE status = 'maintenance'
            LIMIT 8""")
    return render_template("dashboard.html", **ctx)


# ---------------------------------------------------------------------
# Заявки
# ---------------------------------------------------------------------
def ref_data():
    return dict(
        cities=query("SELECT * FROM cities ORDER BY name"),
        cargo_types=query("SELECT * FROM cargo_types ORDER BY id"),
        statuses=query("SELECT * FROM request_statuses ORDER BY sort_order"),
        equipment=query("SELECT * FROM equipment ORDER BY id"),
        clients=query("""SELECT u.id, u.full_name, u.company FROM users u JOIN roles r ON r.id=u.role_id
                         WHERE r.code='client' AND u.is_active ORDER BY u.company NULLS LAST, u.full_name""") if is_staff() else [],
    )


def request_filters(a):
    where, p = [], {}
    if not is_staff():
        where.append("r.client_id = %(uid)s"); p["uid"] = g.user_id
    if a.get("q"):
        # пошук підрядка прискорюється GIN-індексами pg_trgm (міграція V007)
        where.append("""(r.request_number ILIKE %(q)s OR r.client_name ILIKE %(q)s OR r.client_company ILIKE %(q)s
                         OR r.origin_address ILIKE %(q)s OR r.dest_address ILIKE %(q)s OR r.plate_number ILIKE %(q)s
                         OR r.driver_name ILIKE %(q)s
                         OR EXISTS (SELECT 1 FROM cargos c WHERE c.request_id = r.id AND c.description ILIKE %(q)s))""")
        p["q"] = f"%{a['q'].strip()}%"
    for key, col in (("status", "r.status_code"), ("origin", "r.origin_city_id"), ("dest", "r.dest_city_id"),
                     ("client", "r.client_id")):
        if a.get(key):
            where.append(f"{col} = %({key})s"); p[key] = a[key]
    if a.get("cargo_type"):
        where.append("EXISTS (SELECT 1 FROM cargos c WHERE c.request_id = r.id AND c.cargo_type_id = %(ct)s)")
        p["ct"] = a["cargo_type"]
    if a.get("date_from"):
        where.append("r.pickup_at >= %(df)s::date"); p["df"] = a["date_from"]
    if a.get("date_to"):
        where.append("r.pickup_at < %(dt)s::date + 1"); p["dt"] = a["date_to"]
    if a.get("special") == "temp":
        where.append("r.needs_temp")
    elif a.get("special") == "adr":
        where.append("r.needs_adr")
    elif a.get("special") == "equipment":
        where.append("cardinality(r.required_equipment) > 0")
    return where, p


@app.route("/requests")
@login_required
def requests_list():
    a = request.args
    view = a.get("view") or session.get("req_view", "board")
    session["req_view"] = view
    where, p = request_filters(a)
    base = "FROM v_requests_full r" + (" WHERE " + " AND ".join(where) if where else "")
    ctx = dict(ref_data(), view=view, total=scalar("SELECT COUNT(*) " + base, p))
    if view == "board":
        limits = {"DONE": 12, "CANCELLED": 8}
        cols = []
        for s in ctx["statuses"]:
            lim = limits.get(s["code"], 60)
            order = "r.pickup_at DESC" if s["is_final"] else "r.pickup_at"
            rows = query(f"SELECT * {base} {'AND' if where else 'WHERE'} r.status_code = %(sc)s ORDER BY {order} LIMIT {lim}",
                         dict(p, sc=s["code"]))
            cnt = scalar(f"SELECT COUNT(*) {base} {'AND' if where else 'WHERE'} r.status_code = %(sc)s", dict(p, sc=s["code"]))
            cols.append(dict(status=s, rows=rows, count=cnt))
        ctx["columns"] = cols
    else:
        sort = {"pickup": "r.pickup_at, r.id", "-pickup": "r.pickup_at DESC, r.id DESC",
                "created": "r.created_at DESC", "weight": "r.total_weight_kg DESC"}.get(a.get("sort"), "r.pickup_at DESC")
        pg = pagination(ctx["total"], a.get("page", 1, type=int))
        ctx["rows"] = query(f"SELECT * {base} ORDER BY {sort} LIMIT {PER_PAGE} OFFSET {pg['offset']}", p)
        ctx["pg"] = pg
    return render_template("requests_list.html", **ctx)


def read_cargos(f):
    cargos = []
    for i in f.getlist("cargo_idx"):
        def v(name):
            return f.get(f"{name}_{i}", "").strip() or None
        if not v("description"):
            continue
        fragile = bool(f.get(f"is_fragile_{i}"))
        cargos.append(dict(
            cargo_type_id=v("cargo_type_id"), description=v("description"), quantity=v("quantity") or 1,
            unit_weight_kg=v("unit_weight_kg"), length_m=v("length_m"), width_m=v("width_m"), height_m=v("height_m"),
            temp_min_c=v("temp_min_c"), temp_max_c=v("temp_max_c"), adr_class=v("adr_class"),
            is_fragile=fragile, is_stackable=bool(f.get(f"is_stackable_{i}")) and not fragile,
            max_stack_layers=v("max_stack_layers") or 2))
    return cargos


def save_request_items(rid, cargos, equipment_ids):
    execute("DELETE FROM cargos WHERE request_id = %s", (rid,))
    for c in cargos:
        execute("""INSERT INTO cargos (request_id, cargo_type_id, description, quantity, unit_weight_kg, length_m, width_m,
                                       height_m, temp_min_c, temp_max_c, adr_class, is_fragile, is_stackable, max_stack_layers)
                   VALUES (%(rid)s, %(cargo_type_id)s, %(description)s, %(quantity)s, %(unit_weight_kg)s, %(length_m)s,
                           %(width_m)s, %(height_m)s, %(temp_min_c)s, %(temp_max_c)s, %(adr_class)s, %(is_fragile)s,
                           %(is_stackable)s, %(max_stack_layers)s)""", dict(c, rid=rid))
    execute("DELETE FROM request_equipment WHERE request_id = %s", (rid,))
    for e in equipment_ids:
        execute("INSERT INTO request_equipment VALUES (%s, %s)", (rid, e))


def find_or_create_route(client_id, f):
    """Повторне використання маршруту: однаковий маршрут клієнта зберігається один раз (UNIQUE uq_route)."""
    params = (client_id, f["origin_city_id"], f["origin_address"].strip(), f["dest_city_id"], f["dest_address"].strip())
    row = execute("""INSERT INTO routes (client_id, origin_city_id, origin_address, dest_city_id, dest_address, distance_km)
                     VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT ON CONSTRAINT uq_route DO NOTHING RETURNING id""",
                  params + (f["distance_km"],), returning=True)
    if row:
        return row["id"]
    return scalar("""SELECT id FROM routes WHERE client_id=%s AND origin_city_id=%s AND origin_address=%s
                     AND dest_city_id=%s AND dest_address=%s""", params)


def form_context(**kw):
    clients_routes = {}
    for r in query("""SELECT rt.*, oc.name AS oname, dc.name AS dname FROM routes rt
                      JOIN cities oc ON oc.id=rt.origin_city_id JOIN cities dc ON dc.id=rt.dest_city_id
                      WHERE %s OR rt.client_id = %s ORDER BY rt.id""", (is_staff(), g.user_id)):
        clients_routes.setdefault(str(r["client_id"]), []).append(dict(
            id=r["id"], label=f"{r['oname']} → {r['dname']} ({r['origin_address']} → {r['dest_address']})",
            origin_city_id=r["origin_city_id"], origin_address=r["origin_address"], dest_city_id=r["dest_city_id"],
            dest_address=r["dest_address"], distance_km=float(r["distance_km"])))
    dist = {f"{d['city_a']}-{d['city_b']}": float(d["km"]) for d in query("SELECT city_a, city_b, km FROM city_distances")}
    return dict(ref_data(), routes_json=clients_routes, distances=dist, **kw)


@app.route("/requests/new", methods=["GET", "POST"])
@login_required
def request_new():
    f = request.form
    if request.method == "POST":
        cargos = read_cargos(f)
        client_id = f.get("client_id") if is_staff() else g.user_id
        if not cargos:
            flash("Додайте хоча б одну позицію вантажу", "error")
        elif not client_id:
            flash("Оберіть клієнта", "error")
        else:
            def tx():
                route_id = find_or_create_route(client_id, f)
                req = execute("""INSERT INTO transport_requests (client_id, route_id, pickup_at, deliver_by, special_conditions, created_by)
                                 VALUES (%s,%s,%s,%s,NULLIF(%s,''),%s) RETURNING id, request_number""",
                              (client_id, route_id, f["pickup_at"], f["deliver_by"], f.get("special_conditions", "").strip(),
                               g.user_id), returning=True)
                save_request_items(req["id"], cargos, f.getlist("equipment"))
                if f.get("submit_now"):
                    execute("SELECT fn_change_status(%s, 'WAITING', %s, 'Подано на призначення')", (req["id"], g.user_id))
                return req
            req, err = savepoint_run(tx)
            if err:
                flash(err, "error")
            else:
                flash(f"Заявку {req['request_number']} створено", "ok")
                return redirect(url_for("request_detail", rid=req["id"]))
        return render_template("request_form.html", **form_context(r=f, cargos=cargos, mode="new",
                                                                   req_eq=[int(x) for x in f.getlist("equipment")]))
    pickup = (datetime.now() + timedelta(days=2)).replace(hour=8, minute=0, second=0, microsecond=0)
    r = {"pickup_at": to_local_input(pickup), "deliver_by": to_local_input(pickup + timedelta(days=1, hours=10))}
    return render_template("request_form.html", **form_context(r=r, cargos=[], mode="new", req_eq=[]))


def load_request(rid):
    r = query("SELECT * FROM v_requests_full WHERE id = %s", (rid,), one=True)
    if not r:
        abort(404)
    if not is_staff() and r["client_id"] != g.user_id:
        abort(403)
    return r


@app.route("/requests/<int:rid>/edit", methods=["GET", "POST"])
@login_required
def request_edit(rid):
    r = load_request(rid)
    if r["status_code"] not in ("NEW", "WAITING") or (not is_staff() and r["status_code"] != "NEW"):
        flash("Цю заявку вже не можна редагувати", "error")
        return redirect(url_for("request_detail", rid=rid))
    f = request.form
    if request.method == "POST":
        cargos = read_cargos(f)
        if not cargos:
            flash("Додайте хоча б одну позицію вантажу", "error")
        else:
            client_id = f.get("client_id") if is_staff() and f.get("client_id") else r["client_id"]

            def tx():
                route_id = find_or_create_route(client_id, f)
                execute("""UPDATE transport_requests SET client_id=%s, route_id=%s, pickup_at=%s, deliver_by=%s,
                                  special_conditions=NULLIF(%s,'') WHERE id=%s""",
                        (client_id, route_id, f["pickup_at"], f["deliver_by"], f.get("special_conditions", "").strip(), rid))
                save_request_items(rid, cargos, f.getlist("equipment"))
            _, err = savepoint_run(tx)
            if err:
                flash(err, "error")
            else:
                flash("Зміни збережено", "ok")
                return redirect(url_for("request_detail", rid=rid))
        return render_template("request_form.html", **form_context(
            r=dict(f, id=rid, request_number=r["request_number"]), cargos=cargos, mode="edit",
            req_eq=[int(x) for x in f.getlist("equipment")]))
    full = dict(r, pickup_at=to_local_input(r["pickup_at"]), deliver_by=to_local_input(r["deliver_by"]))
    cargos = query("SELECT * FROM cargos WHERE request_id=%s ORDER BY id", (rid,))
    req_eq = [x["equipment_id"] for x in query("SELECT equipment_id FROM request_equipment WHERE request_id=%s", (rid,))]
    return render_template("request_form.html", **form_context(r=full, cargos=cargos, mode="edit", req_eq=req_eq))


@app.route("/requests/<int:rid>")
@login_required
def request_detail(rid):
    r = load_request(rid)
    cargos = query("""SELECT c.*, ct.name AS type_name FROM cargos c JOIN cargo_types ct ON ct.id=c.cargo_type_id
                      WHERE c.request_id=%s ORDER BY c.id""", (rid,))
    req = query("SELECT * FROM v_request_requirements WHERE request_id=%s", (rid,), one=True)
    req_eq = query("""SELECT e.* FROM request_equipment re JOIN equipment e ON e.id = re.equipment_id
                      WHERE re.request_id=%s ORDER BY e.id""", (rid,))
    history = query("""SELECT h.*, ns.name AS new_name, ns.code AS new_code, u.full_name AS who
                       FROM status_history h JOIN request_statuses ns ON ns.id = h.new_status_id
                       LEFT JOIN users u ON u.id = h.changed_by
                       WHERE h.request_id=%s ORDER BY h.changed_at, h.id""", (rid,))
    assignments = query("""SELECT a.*, v.plate_number, v.brand_model, d.full_name AS driver_name, d.phone AS driver_phone,
                                  u.full_name AS assigned_by_name, c.name AS from_city
                           FROM assignments a JOIN vehicles v ON v.id=a.vehicle_id JOIN drivers d ON d.id=a.driver_id
                           JOIN users u ON u.id=a.assigned_by JOIN cities c ON c.id=a.approach_from_city_id
                           WHERE a.request_id=%s ORDER BY a.assigned_at DESC""", (rid,))
    transitions = query("""SELECT t.code, t.name FROM status_transitions st JOIN request_statuses t ON t.id = st.to_status_id
                           WHERE st.from_status_id = %s AND t.code <> 'ASSIGNED' ORDER BY t.sort_order""", (r["status_id"],))
    if not is_staff():
        transitions = [t for t in transitions if (r["status_code"] == "NEW" and t["code"] in ("WAITING", "CANCELLED"))
                       or (r["status_code"] == "WAITING" and t["code"] == "CANCELLED")]
    matches, drivers, chosen, rules = [], [], None, {}
    if is_staff() and r["status_code"] == "WAITING":
        matches = query("SELECT * FROM fn_match_vehicles(%s)", (rid,))
        rules = {x["code"]: x for x in query("SELECT * FROM match_rules ORDER BY sort_order")}
        chosen = request.args.get("vehicle_id", type=int)
        if chosen is None:
            best = next((m for m in matches if m["is_suitable"]), None)
            chosen = best["vehicle_id"] if best else None
        if chosen:
            drivers = query("SELECT * FROM fn_match_drivers(%s, %s)", (rid, chosen))
    trip_h = scalar("""SELECT MIN(fn_trip_hours(%s, avg_speed_kmh)) FROM vehicle_types""", (r["distance_km"],))
    token = scalar("SELECT tracking_token FROM transport_requests WHERE id = %s", (rid,))
    tracking_url = url_for("tracking", token=token, _external=True)
    return render_template("request_detail.html", r=r, cargos=cargos, req=req, req_eq=req_eq, history=history,
                           assignments=assignments, transitions=transitions, matches=matches, drivers=drivers,
                           chosen=chosen, rules=rules, trip_h=trip_h, tracking_url=tracking_url,
                           suitable=[m for m in matches if m["is_suitable"]],
                           rejected=[m for m in matches if not m["is_suitable"]])


@app.route("/requests/<int:rid>/status", methods=["POST"])
@login_required
def request_status(rid):
    r = load_request(rid)
    code = request.form["status"]
    if not is_staff() and not ((r["status_code"] == "NEW" and code in ("WAITING", "CANCELLED"))
                               or (r["status_code"] == "WAITING" and code == "CANCELLED")):
        abort(403)
    _, err = savepoint_run(lambda: execute("SELECT fn_change_status(%s, %s, %s, NULLIF(%s,''))",
                                           (rid, code, g.user_id, request.form.get("comment", "").strip())))
    flash(err or "Статус змінено", "error" if err else "ok")
    return redirect(url_for("request_detail", rid=rid))


@app.route("/requests/<int:rid>/assign", methods=["POST"])
@roles_required("admin", "dispatcher")
def request_assign(rid):
    load_request(rid)
    _, err = savepoint_run(lambda: execute(
        # часове вікно і подачу обчислює тригер assignments_before_insert (NOT NULL перевіряється після нього)
        "INSERT INTO assignments (request_id, vehicle_id, driver_id, assigned_by) VALUES (%s, %s, %s, %s)",
        (rid, request.form["vehicle_id"], request.form["driver_id"], g.user_id)))
    flash(err or "ТЗ і водія призначено", "error" if err else "ok")
    return redirect(url_for("request_detail", rid=rid))


@app.route("/requests/<int:rid>/auto-assign", methods=["POST"])
@roles_required("admin", "dispatcher")
def request_auto_assign(rid):
    load_request(rid)
    _, err = savepoint_run(lambda: execute("SELECT fn_auto_assign(%s, %s)", (rid, g.user_id)))
    flash(err or "Призначено найвигідніший ТЗ і вільного водія", "error" if err else "ok")
    return redirect(url_for("request_detail", rid=rid))


@app.route("/requests/<int:rid>/unassign", methods=["POST"])
@roles_required("admin", "dispatcher")
def request_unassign(rid):
    reason = request.form.get("reason", "").strip() or "Скасовано диспетчером"
    _, err = savepoint_run(lambda: execute(
        "UPDATE assignments SET is_active = FALSE, cancel_reason = %s WHERE request_id = %s AND is_active", (reason, rid)))
    flash(err or "Призначення скасовано — заявка знову очікує ресурсів", "error" if err else "ok")
    return redirect(url_for("request_detail", rid=rid))


@app.route("/requests/<int:rid>/tracking/regenerate", methods=["POST"])
@login_required
def tracking_regenerate(rid):
    load_request(rid)                     # клієнт — лише свою заявку, персонал — будь-яку
    execute("SELECT fn_regenerate_tracking_token(%s)", (rid,))
    flash("Створено нове посилання для відстеження. Старе більше не працює.", "ok")
    return redirect(url_for("request_detail", rid=rid) + "#tracking")


@app.route("/t/<token>")
def tracking(token):
    """Публічна сторінка відстеження вантажу: без входу, лише безпечні дані з v_tracking."""
    if len(token) != 32 or not all(c in "0123456789abcdef" for c in token):
        abort(404)
    t = query("SELECT * FROM v_tracking WHERE tracking_token = %s", (token,), one=True)
    if not t:
        abort(404)
    events = query("""SELECT * FROM v_tracking_events WHERE tracking_token = %s
                      ORDER BY changed_at""", (token,))
    resp = app.make_response(render_template("track.html", t=t, events=events))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex"          # посилання не повинне потрапити в пошукові системи
    return resp


@app.route("/routes")
@login_required
def routes_page():
    p = {"uid": g.user_id}
    rows = query(f"""SELECT rt.*, oc.name AS origin_city, dc.name AS dest_city, u.full_name AS client_name, u.company,
                            COUNT(r.id) AS requests, MAX(r.pickup_at) AS last_pickup
                     FROM routes rt JOIN cities oc ON oc.id=rt.origin_city_id JOIN cities dc ON dc.id=rt.dest_city_id
                     JOIN users u ON u.id = rt.client_id LEFT JOIN transport_requests r ON r.route_id = rt.id
                     {'' if is_staff() else 'WHERE rt.client_id = %(uid)s'}
                     GROUP BY rt.id, oc.name, dc.name, u.full_name, u.company
                     ORDER BY u.company NULLS LAST, COUNT(r.id) DESC""", p)
    groups = OrderedDict()
    for r in rows:
        groups.setdefault(r["company"] or r["client_name"], []).append(r)
    return render_template("routes.html", groups=groups)


# ---------------------------------------------------------------------
# Транспортні засоби
# ---------------------------------------------------------------------
@app.route("/vehicles")
@roles_required("admin", "dispatcher")
def vehicles_list():
    a = request.args
    where, p = [], {}
    if a.get("q"):
        where.append("(v.plate_number ILIKE %(q)s OR v.brand_model ILIKE %(q)s OR v.type_name ILIKE %(q)s)")
        p["q"] = f"%{a['q'].strip().upper() if len(a['q'].strip()) <= 8 else a['q'].strip()}%"
    if a.get("body"):
        where.append("v.body_type_id = %(body)s"); p["body"] = a["body"]
    if a.get("status"):
        where.append("v.status = %(st)s"); p["st"] = a["status"]
    else:
        where.append("v.status <> 'decommissioned'")
    if a.get("city"):
        where.append("v.base_city_id = %(city)s"); p["city"] = a["city"]
    if a.get("min_weight"):
        where.append("v.max_weight_kg >= %(mw)s"); p["mw"] = a["min_weight"]
    if a.get("equipment"):
        where.append("EXISTS (SELECT 1 FROM vehicle_equipment ve WHERE ve.vehicle_id = v.id AND ve.equipment_id = %(eq)s)")
        p["eq"] = a["equipment"]
    if a.get("free_on"):
        where.append("""NOT EXISTS (SELECT 1 FROM assignments x WHERE x.vehicle_id = v.id AND x.is_active
                        AND tstzrange(x.planned_start, x.planned_end) && tstzrange(%(fo)s::date, %(fo)s::date + 1))""")
        p["fo"] = a["free_on"]
    rows = query("SELECT v.* FROM v_vehicles_full v" + (" WHERE " + " AND ".join(where) if where else "")
                 + " ORDER BY v.body_type_id, v.max_weight_kg, v.plate_number", p)
    groups = OrderedDict()
    for v in rows:
        groups.setdefault(v["body_name"], []).append(v)
    return render_template("vehicles_list.html", groups=groups, total=len(rows),
                           bodies=query("SELECT * FROM body_types ORDER BY id"),
                           cities=query("SELECT * FROM cities WHERE id IN (SELECT base_city_id FROM vehicles) ORDER BY name"),
                           equipment=query("SELECT * FROM equipment ORDER BY id"))


@app.route("/vehicles/new", methods=["GET", "POST"])
@app.route("/vehicles/<int:vid>/edit", methods=["GET", "POST"])
@roles_required("admin", "dispatcher")
def vehicle_form(vid=None):
    v = query("SELECT * FROM vehicles WHERE id=%s", (vid,), one=True) if vid else {}
    if vid and not v:
        abort(404)
    eq_ids = [x["equipment_id"] for x in query("SELECT equipment_id FROM vehicle_equipment WHERE vehicle_id=%s", (vid,))] if vid else []
    if request.method == "POST":
        f = request.form
        eq_ids = [int(x) for x in f.getlist("equipment")]
        params = (f["plate_number"].strip().upper().replace(" ", ""), f["vehicle_type_id"], f["brand_model"].strip(),
                  f["manufacture_year"], f.get("vin", "").strip().upper(), f["base_city_id"], f.get("mileage_km") or 0,
                  f["status"], f.get("notes", "").strip())

        def tx():
            if vid:
                execute("""UPDATE vehicles SET plate_number=%s, vehicle_type_id=%s, brand_model=%s, manufacture_year=%s,
                           vin=NULLIF(%s,''), base_city_id=%s, mileage_km=%s, status=%s, notes=NULLIF(%s,'') WHERE id=%s""",
                        params + (vid,))
                new_id = vid
            else:
                new_id = execute("""INSERT INTO vehicles (plate_number, vehicle_type_id, brand_model, manufacture_year, vin,
                                       base_city_id, mileage_km, status, notes)
                                    VALUES (%s,%s,%s,%s,NULLIF(%s,''),%s,%s,%s,NULLIF(%s,'')) RETURNING id""",
                                 params, returning=True)["id"]
            execute("DELETE FROM vehicle_equipment WHERE vehicle_id=%s", (new_id,))
            for e in eq_ids:
                execute("INSERT INTO vehicle_equipment VALUES (%s,%s)", (new_id, e))
            return new_id
        new_id, err = savepoint_run(tx)
        if err:
            flash(err, "error")
            v = dict(f)
        else:
            flash("Транспортний засіб збережено", "ok")
            return redirect(url_for("vehicle_detail", vid=new_id))
    return render_template("vehicle_form.html", v=v, vid=vid, eq_ids=eq_ids,
                           types=query("""SELECT vt.*, bt.name AS body_name FROM vehicle_types vt
                                          JOIN body_types bt ON bt.id=vt.body_type_id ORDER BY bt.id, vt.max_weight_kg"""),
                           cities=query("SELECT * FROM cities ORDER BY name"),
                           equipment=query("SELECT * FROM equipment ORDER BY id"))


@app.route("/vehicles/<int:vid>")
@roles_required("admin", "dispatcher")
def vehicle_detail(vid):
    v = query("SELECT * FROM v_vehicles_full WHERE id=%s", (vid,), one=True)
    if not v:
        abort(404)
    usage = query("SELECT * FROM v_vehicle_usage WHERE vehicle_id=%s", (vid,), one=True)
    pg = pagination(scalar("SELECT COUNT(*) FROM assignments WHERE vehicle_id=%s", (vid,)), request.args.get("page", 1, type=int))
    trips = query(f"""SELECT a.*, r.request_number, r.id AS rid, s.name AS status_name, s.code AS status_code,
                            oc.name AS origin_city, dc.name AS dest_city, d.full_name AS driver_name, fc.name AS from_city
                     FROM assignments a JOIN transport_requests r ON r.id=a.request_id
                     JOIN request_statuses s ON s.id=r.status_id JOIN routes rt ON rt.id=r.route_id
                     JOIN cities oc ON oc.id=rt.origin_city_id JOIN cities dc ON dc.id=rt.dest_city_id
                     JOIN cities fc ON fc.id=a.approach_from_city_id JOIN drivers d ON d.id=a.driver_id
                     WHERE a.vehicle_id=%s ORDER BY a.planned_start DESC LIMIT {PER_PAGE} OFFSET {pg['offset']}""", (vid,))
    cargo = query("""SELECT ct.name FROM body_cargo_compatibility b JOIN cargo_types ct ON ct.id=b.cargo_type_id
                     WHERE b.body_type_id=%s ORDER BY ct.id""", (v["body_type_id"],))
    return render_template("vehicle_detail.html", v=v, usage=usage, trips=trips, cargo=cargo, pg=pg)


@app.route("/vehicle-types", methods=["GET", "POST"])
@roles_required("admin", "dispatcher")
def vehicle_types():
    if request.method == "POST":
        if g.user["role"] != "admin":
            abort(403)
        f = request.form
        refr = bool(f.get("is_refrigerated"))
        _, err = savepoint_run(lambda: execute(
            """INSERT INTO vehicle_types (name, body_type_id, required_license, max_weight_kg, max_volume_m3, inner_length_m,
                   inner_width_m, inner_height_m, is_refrigerated, temp_min_c, temp_max_c, adr_allowed, avg_speed_kmh, cost_per_km)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (f["name"].strip(), f["body_type_id"], f["required_license"], f["max_weight_kg"], f["max_volume_m3"],
             f["inner_length_m"], f["inner_width_m"], f["inner_height_m"], refr,
             (f.get("temp_min_c") or None) if refr else None, (f.get("temp_max_c") or None) if refr else None,
             bool(f.get("adr_allowed")), f.get("avg_speed_kmh") or 65, f["cost_per_km"])))
        flash(err or "Тип ТЗ додано", "error" if err else "ok")
        return redirect(url_for("vehicle_types"))
    rows = query("""SELECT vt.*, bt.name AS body_name, (SELECT COUNT(*) FROM vehicles v WHERE v.vehicle_type_id=vt.id
                    AND v.status <> 'decommissioned') AS cnt
                    FROM vehicle_types vt JOIN body_types bt ON bt.id=vt.body_type_id ORDER BY bt.id, vt.max_weight_kg""")
    groups = OrderedDict()
    for t in rows:
        groups.setdefault(t["body_name"], []).append(t)
    return render_template("vehicle_types.html", groups=groups,
                           bodies=query("SELECT * FROM body_types ORDER BY id"),
                           licenses=query("SELECT * FROM license_categories ORDER BY code"))


# ---------------------------------------------------------------------
# Водії
# ---------------------------------------------------------------------
@app.route("/drivers")
@roles_required("admin", "dispatcher")
def drivers_list():
    a = request.args
    where, p = [], {}
    if a.get("q"):
        where.append("(d.full_name ILIKE %(q)s OR d.phone ILIKE %(q)s OR d.license_number ILIKE %(q)s)")
        p["q"] = f"%{a['q'].strip()}%"
    if a.get("category"):
        where.append("EXISTS (SELECT 1 FROM driver_licenses l WHERE l.driver_id=d.id AND l.category_code=%(cat)s)")
        p["cat"] = a["category"]
    if a.get("adr"):
        where.append("d.adr_certificate_until >= CURRENT_DATE")
    if a.get("free_on"):
        where.append("""NOT EXISTS (SELECT 1 FROM assignments x WHERE x.driver_id=d.id AND x.is_active
                          AND tstzrange(x.planned_start, x.planned_end) && tstzrange(%(fo)s::date, %(fo)s::date + 1))
                        AND NOT EXISTS (SELECT 1 FROM driver_unavailability u WHERE u.driver_id=d.id
                          AND %(fo)s::date BETWEEN u.date_from AND u.date_to)""")
        p["fo"] = a["free_on"]
    rows = query("SELECT d.* FROM v_drivers_full d" + (" WHERE " + " AND ".join(where) if where else "")
                 + " ORDER BY d.full_name", p)
    groups = OrderedDict((k, []) for k in DRIVER_STATE)
    for d in rows:
        groups[d["state"]].append(d)
    return render_template("drivers_list.html", groups=groups, total=len(rows),
                           categories=query("SELECT * FROM license_categories ORDER BY code"))


@app.route("/drivers/new", methods=["GET", "POST"])
@app.route("/drivers/<int:did>/edit", methods=["GET", "POST"])
@roles_required("admin", "dispatcher")
def driver_form(did=None):
    d = query("SELECT * FROM v_drivers_full WHERE id=%s", (did,), one=True) if did else {}
    if did and not d:
        abort(404)
    cats = [x["category_code"] for x in query("SELECT category_code FROM driver_licenses WHERE driver_id=%s", (did,))] if did else []
    if request.method == "POST":
        f = request.form
        cats = f.getlist("categories")
        params = (f["full_name"].strip(), f["phone"].strip(), f["license_number"].strip().upper(),
                  f["license_valid_until"], f.get("adr_certificate_until") or None, f.get("experience_years") or 0,
                  f.get("hired_at") or date.today(), bool(f.get("is_active")))

        def tx():
            if did:
                execute("""UPDATE drivers SET full_name=%s, phone=%s, license_number=%s, license_valid_until=%s,
                           adr_certificate_until=%s, experience_years=%s, hired_at=%s, is_active=%s WHERE id=%s""", params + (did,))
                new_id = did
            else:
                new_id = execute("""INSERT INTO drivers (full_name, phone, license_number, license_valid_until,
                                    adr_certificate_until, experience_years, hired_at, is_active)
                                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", params, returning=True)["id"]
            execute("DELETE FROM driver_licenses WHERE driver_id=%s", (new_id,))
            for c in cats:
                execute("INSERT INTO driver_licenses VALUES (%s,%s)", (new_id, c))
            return new_id
        new_id, err = savepoint_run(tx)
        if err:
            flash(err, "error")
            d = dict(f)
        else:
            flash("Дані водія збережено", "ok")
            return redirect(url_for("driver_detail", did=new_id))
    return render_template("driver_form.html", d=d, did=did, cats=cats,
                           categories=query("SELECT * FROM license_categories ORDER BY code"))


@app.route("/drivers/<int:did>")
@roles_required("admin", "dispatcher")
def driver_detail(did):
    d = query("SELECT * FROM v_drivers_full WHERE id=%s", (did,), one=True)
    if not d:
        abort(404)
    pg = pagination(scalar("SELECT COUNT(*) FROM assignments WHERE driver_id=%s", (did,)), request.args.get("page", 1, type=int))
    trips = query(f"""SELECT a.*, r.request_number, r.id AS rid, s.name AS status_name, s.code AS status_code,
                            oc.name AS origin_city, dc.name AS dest_city, v.plate_number
                     FROM assignments a JOIN transport_requests r ON r.id=a.request_id
                     JOIN request_statuses s ON s.id=r.status_id JOIN routes rt ON rt.id=r.route_id
                     JOIN cities oc ON oc.id=rt.origin_city_id JOIN cities dc ON dc.id=rt.dest_city_id
                     JOIN vehicles v ON v.id=a.vehicle_id
                     WHERE a.driver_id=%s ORDER BY a.planned_start DESC LIMIT {PER_PAGE} OFFSET {pg['offset']}""", (did,))
    absences = query("SELECT * FROM driver_unavailability WHERE driver_id=%s ORDER BY date_from DESC", (did,))
    return render_template("driver_detail.html", d=d, trips=trips, absences=absences, pg=pg)


@app.route("/drivers/<int:did>/absence", methods=["POST"])
@roles_required("admin", "dispatcher")
def driver_absence(did):
    f = request.form
    _, err = savepoint_run(lambda: execute(
        "INSERT INTO driver_unavailability (driver_id, date_from, date_to, reason) VALUES (%s,%s,%s,%s)",
        (did, f["date_from"], f["date_to"], f["reason"].strip())))
    flash(err or "Період недоступності додано", "error" if err else "ok")
    return redirect(url_for("driver_detail", did=did))


# ---------------------------------------------------------------------
# Історія та звіти
# ---------------------------------------------------------------------
WEEKDAYS = ["пн", "вт", "ср", "чт", "пт", "сб", "нд"]


@app.route("/fleet/schedule")
@roles_required("admin", "dispatcher")
def fleet_schedule():
    """Діаграма Ганта: рейси кожного ТЗ у вікні 3/7/14 днів."""
    a = request.args
    days = a.get("days", 7, type=int)
    days = days if days in (3, 7, 14) else 7
    try:
        start = date.fromisoformat(a["start"]) if a.get("start") else date.today() - timedelta(days=1)
    except ValueError:
        start = date.today() - timedelta(days=1)
    end = start + timedelta(days=days)
    p = {"f": start, "t": end, "body": a.get("body") or None}
    # межі вікна — локальні півночі (сесія БД працює в Europe/Kyiv)
    win = query("SELECT %(f)s::date::timestamptz AS f, %(t)s::date::timestamptz AS t, now() AS now", p, one=True)
    total = (win["t"] - win["f"]).total_seconds()
    now_pct = (win["now"] - win["f"]).total_seconds() / total * 100
    vehicles = query("""
        SELECT v.id, v.plate_number, v.type_name, v.body_type_id, v.body_name, v.status, v.base_city, l.*
        FROM v_vehicles_full v
        JOIN fn_fleet_load(%(f)s::date::timestamptz, %(t)s::date::timestamptz) l ON l.vehicle_id = v.id
        WHERE %(body)s::int IS NULL OR v.body_type_id = %(body)s::int
        ORDER BY v.body_type_id, l.utilization_pct DESC NULLS LAST, v.plate_number""", p)
    bars = query("""
        WITH w AS (SELECT %(f)s::date::timestamptz AS f, %(t)s::date::timestamptz AS t)
        SELECT s.*,
               100 * EXTRACT(EPOCH FROM GREATEST(s.span_start, w.f) - w.f) / EXTRACT(EPOCH FROM w.t - w.f) AS left_pct,
               100 * EXTRACT(EPOCH FROM LEAST(s.span_end, w.t) - GREATEST(s.span_start, w.f)) / EXTRACT(EPOCH FROM w.t - w.f) AS width_pct,
               -- частка подачі (порожній пробіг) у видимій частині смуги
               100 * EXTRACT(EPOCH FROM GREATEST(LEAST(s.load_start, w.t) - GREATEST(s.span_start, w.f), interval '0'))
                   / NULLIF(EXTRACT(EPOCH FROM LEAST(s.span_end, w.t) - GREATEST(s.span_start, w.f)), 0) AS approach_pct,
               s.span_start < w.f AS cut_left, s.span_end > w.t AS cut_right
        FROM v_fleet_schedule s, w
        WHERE tstzrange(s.span_start, s.span_end) && tstzrange(w.f, w.t)
        ORDER BY s.span_start""", p)
    by_vehicle = defaultdict(list)
    for b in bars:
        by_vehicle[b["vehicle_id"]].append(b)
    groups = OrderedDict()
    for v in vehicles:
        groups.setdefault(v["body_name"], []).append(v)
    active = [v for v in vehicles if v["status"] == "active"]
    busy_h = sum(float(v["busy_hours"]) for v in active)
    avail_h = sum(float(v["available_hours"]) for v in active)
    summary = {
        "util": round(100 * busy_h / avail_h, 1) if avail_h else None,
        "trips": len(bars),
        "busy_h": busy_h,
        "idle": sum(1 for v in active if v["trips"] == 0),
        "active": len(active),
        "top": max(active, key=lambda v: v["utilization_pct"] or 0, default=None),
    }
    day_list = [{"d": start + timedelta(days=i), "wd": WEEKDAYS[(start + timedelta(days=i)).weekday()],
                 "today": start + timedelta(days=i) == date.today()} for i in range(days)]
    return render_template("fleet_schedule.html", groups=groups, by_vehicle=by_vehicle, summary=summary,
                           days=days, start=start, last_day=end - timedelta(days=1), day_list=day_list,
                           now_pct=now_pct if 0 <= now_pct <= 100 else None,
                           prev_start=start - timedelta(days=days), next_start=start + timedelta(days=days),
                           bodies=query("SELECT * FROM body_types ORDER BY id"))


@app.route("/history")
@roles_required("admin", "dispatcher")
def history():
    a = request.args
    where, p = [], {}
    for key, col in (("vehicle", "t.vehicle_id"), ("driver", "t.driver_id")):
        if a.get(key):
            where.append(f"{col} = %({key})s"); p[key] = a[key]
    if a.get("date_from"):
        where.append("t.actual_end >= %(df)s::date"); p["df"] = a["date_from"]
    if a.get("date_to"):
        where.append("t.actual_end < %(dt)s::date + 1"); p["dt"] = a["date_to"]
    if a.get("late"):
        where.append("NOT t.on_time")
    base = "FROM v_completed_trips t" + (" WHERE " + " AND ".join(where) if where else "")
    totals = query(f"""SELECT COUNT(*) trips, COALESCE(SUM(distance_km + approach_km),0) km, COALESCE(SUM(total_weight_kg),0) weight,
                              COALESCE(SUM(cost),0) revenue, ROUND(100.0 * COUNT(*) FILTER (WHERE on_time) / NULLIF(COUNT(*),0), 1) on_time,
                              ROUND(100 * SUM(approach_km) / NULLIF(SUM(distance_km + approach_km),0), 1) empty_share {base}""", p, one=True)
    pg = pagination(totals["trips"], a.get("page", 1, type=int))
    trips = query(f"SELECT * {base} ORDER BY t.actual_end DESC LIMIT {PER_PAGE} OFFSET {pg['offset']}", p)
    usage = query("SELECT * FROM v_vehicle_usage WHERE trips_done > 0 ORDER BY total_revenue DESC")
    return render_template("history.html", trips=trips, usage=usage, totals=totals, pg=pg,
                           vehicles=query("SELECT id, plate_number FROM vehicles ORDER BY plate_number"),
                           drivers_all=query("SELECT id, full_name FROM drivers ORDER BY full_name"))


# ---------------------------------------------------------------------
# Налаштування: правила, нормативи, користувачі
# ---------------------------------------------------------------------
@app.route("/settings/rules", methods=["GET", "POST"])
@roles_required("admin", "dispatcher")
def rules_page():
    if request.method == "POST":
        if g.user["role"] != "admin":
            abort(403)
        f = request.form

        def tx():
            enabled = set(f.getlist("enabled"))
            for r in query("SELECT code FROM match_rules"):
                execute("UPDATE match_rules SET is_enabled=%s WHERE code=%s", (r["code"] in enabled, r["code"]))
            for prm in query("SELECT code FROM planning_params"):
                if f.get(f"param_{prm['code']}"):
                    execute("UPDATE planning_params SET value=%s WHERE code=%s",
                            (f[f"param_{prm['code']}"].replace(",", "."), prm["code"]))
        _, err = savepoint_run(tx)
        flash(err or "Налаштування збережено — підбір уже враховує зміни", "error" if err else "ok")
        return redirect(url_for("rules_page"))
    compat = query("""SELECT bt.name AS body, ct.name AS cargo,
                             EXISTS (SELECT 1 FROM body_cargo_compatibility x WHERE x.body_type_id=bt.id AND x.cargo_type_id=ct.id) AS ok
                      FROM body_types bt CROSS JOIN cargo_types ct ORDER BY bt.id, ct.id""")
    return render_template("rules.html", rules=query("SELECT * FROM match_rules ORDER BY sort_order"),
                           params=query("SELECT * FROM planning_params ORDER BY code"),
                           bodies=list(dict.fromkeys(c["body"] for c in compat)),
                           cargos=list(dict.fromkeys(c["cargo"] for c in compat)),
                           matrix={(c["body"], c["cargo"]): c["ok"] for c in compat},
                           equipment=query("SELECT * FROM equipment ORDER BY id"),
                           migrations=query("SELECT * FROM schema_migrations ORDER BY version"))


@app.route("/settings/users", methods=["GET", "POST"])
@roles_required("admin")
def users_page():
    if request.method == "POST":
        f = request.form
        if f.get("action") == "create":
            if len(f.get("password", "")) < 8:
                err = "Пароль має містити щонайменше 8 символів"
            else:
                _, err = savepoint_run(lambda: execute(
                    """INSERT INTO users (email, password_hash, full_name, phone, company, role_id)
                       VALUES (lower(%s),%s,%s,NULLIF(%s,''),NULLIF(%s,''),%s)""",
                    (f["email"].strip(), generate_password_hash(f["password"]), f["full_name"].strip(),
                     f.get("phone", ""), f.get("company", ""), f["role_id"])))
        else:
            uid = int(f["user_id"])
            if uid == g.user_id:
                err = "Власну роль і доступ змінити не можна"
            else:
                _, err = savepoint_run(lambda: execute("UPDATE users SET role_id=%s, is_active=%s WHERE id=%s",
                                                       (f["role_id"], bool(f.get("is_active")), uid)))
        flash(err or "Збережено", "error" if err else "ok")
        return redirect(url_for("users_page"))
    users = query("""SELECT u.*, r.name AS role_name, r.code AS role_code,
                            (SELECT COUNT(*) FROM transport_requests t WHERE t.client_id=u.id) AS requests
                     FROM users u JOIN roles r ON r.id=u.role_id ORDER BY r.id, u.company NULLS FIRST, u.full_name""")
    groups = OrderedDict()
    for u in users:
        groups.setdefault(u["role_name"], []).append(u)
    return render_template("users.html", groups=groups, roles=query("SELECT * FROM roles ORDER BY id"))


@app.route("/api/distance")
@login_required
def api_distance():
    a, b = request.args.get("a", type=int), request.args.get("b", type=int)
    return jsonify(km=float(scalar("SELECT fn_distance(%s, %s)", (a, b)) or 0) if a and b else None)


if __name__ == "__main__":
    port = int(config.get("APP_PORT", 5050))
    try:
        from waitress import serve
        print(f" * ВантажЛогістик: http://127.0.0.1:{port}  (сервер waitress, Ctrl+C — зупинити)")
        serve(app, host="127.0.0.1", port=port, threads=8)
    except ImportError:
        app.run(host="127.0.0.1", port=port)
