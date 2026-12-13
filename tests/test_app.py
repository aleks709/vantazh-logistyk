"""Тести вебзастосунку: безпека, права доступу, повний цикл заявки через інтерфейс."""
import re
from datetime import datetime, timedelta


def csrf(client):
    with client.session_transaction() as s:
        s.setdefault("csrf", "test-token")
        return s["csrf"]


def login(client, email, password="demo123"):
    client.post("/logout", data={"_csrf": csrf(client)})
    return client.post("/login", data={"email": email, "password": password, "_csrf": csrf(client)})


def test_post_without_csrf_rejected(client):
    r = client.post("/login", data={"email": "dispatcher@freight.ua", "password": "demo123"})
    assert r.status_code == 400


def test_login_rate_limit(client):
    for _ in range(5):
        login(client, "ratelimit@test.ua", "wrong")
    r = login(client, "ratelimit@test.ua", "wrong")
    assert r.status_code == 429


def test_security_headers(client):
    r = client.get("/login")
    assert r.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_pages_require_login(client):
    assert client.get("/requests").status_code == 302


def test_client_sees_only_own_requests(client):
    login(client, "client@freight.ua")
    assert client.get("/vehicles").status_code == 403
    assert client.get("/settings/users").status_code == 403
    html = client.get("/requests?view=list").get_data(as_text=True)
    assert "Молочний край" in html or "Нічого не знайдено" in html
    assert "БудМонтаж" not in html


def test_dispatcher_pages(client):
    assert login(client, "dispatcher@freight.ua").status_code == 302
    for url in ["/", "/requests?view=board", "/requests?view=list&page=2", "/requests?view=list&q=ВП",
                "/vehicles", "/drivers", "/history", "/routes", "/settings/rules", "/vehicle-types", "/requests/new",
                "/fleet/schedule", "/fleet/schedule?days=3&start=2026-01-05", "/fleet/schedule?days=14&body=1"]:
        assert client.get(url).status_code == 200, url


def test_full_request_flow_through_web(client, admin_db):
    login(client, "dispatcher@freight.ua")
    pickup = (datetime.now() + timedelta(days=30)).replace(hour=9, minute=0)
    form = {"_csrf": csrf(client), "client_id": "", "origin_city_id": "", "origin_address": "вул. Тестова, 1",
            "dest_city_id": "", "dest_address": "вул. Тестова, 2", "distance_km": "540",
            "pickup_at": pickup.strftime("%Y-%m-%dT%H:%M"), "deliver_by": (pickup + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M"),
            "cargo_idx": "0", "cargo_type_id_0": "1", "description_0": "Автотест: коробки", "quantity_0": "6",
            "unit_weight_kg_0": "300", "length_m_0": "1.2", "width_m_0": "0.8", "height_m_0": "1.2",
            "is_stackable_0": "on", "max_stack_layers_0": "2", "submit_now": "1"}
    page = client.get("/requests/new").get_data(as_text=True)
    form["client_id"] = re.search(r'<option value="(\d+)"\s*>ТОВ «Молочний край»', page).group(1)
    form["origin_city_id"] = re.search(r'<option value="(\d+)"\s*>Київ</option>', page).group(1)
    form["dest_city_id"] = re.search(r'<option value="(\d+)"\s*>Львів</option>', page).group(1)
    r = client.post("/requests/new", data=form)
    assert r.status_code == 302, r.get_data(as_text=True)[:500]
    rid = int(r.headers["Location"].rstrip("/").split("/")[-1])
    detail = client.get(f"/requests/{rid}").get_data(as_text=True)
    assert "Підбір транспорту" in detail and "Придатних" in detail
    r = client.post(f"/requests/{rid}/auto-assign", data={"_csrf": csrf(client)}, follow_redirects=True)
    assert "Призначено найвигідніший" in r.get_data(as_text=True)
    r = client.post(f"/requests/{rid}/status", data={"_csrf": csrf(client), "status": "CANCELLED"}, follow_redirects=True)
    assert "Статус змінено" in r.get_data(as_text=True)
    # прибрати тестові дані (тест працює через справжній сайт, тож дані зафіксовано)
    admin_db.execute("SELECT route_id FROM transport_requests WHERE id=%s", (rid,))
    route = admin_db.fetchone()["route_id"]
    admin_db.execute("DELETE FROM transport_requests WHERE id=%s", (rid,))
    admin_db.execute("DELETE FROM routes WHERE id=%s AND NOT EXISTS (SELECT 1 FROM transport_requests WHERE route_id=%s)", (route, route))
    admin_db.connection.commit()


def test_tracking_page_is_public_and_safe(client, admin_db):
    admin_db.execute("""SELECT r.tracking_token, r.request_number, u.email, u.company
                        FROM transport_requests r JOIN users u ON u.id = r.client_id
                        WHERE r.status_id = (SELECT id FROM request_statuses WHERE code='IN_TRANSIT') LIMIT 1""")
    t = admin_db.fetchone()
    html = client.get(f"/t/{t['tracking_token']}").get_data(as_text=True)
    assert t["request_number"] in html and "Вантаж у дорозі" in html
    assert t["email"] not in html and "₴" not in html          # без контактів клієнта і вартості
    assert client.get("/t/" + "0" * 32).status_code == 404
    assert client.get("/t/not-a-token").status_code == 404


def test_tracking_token_regeneration_revokes_old_link(client, admin_db):
    login(client, "client@freight.ua")
    admin_db.execute("""SELECT r.id, r.tracking_token FROM transport_requests r JOIN users u ON u.id=r.client_id
                        WHERE u.email='client@freight.ua' LIMIT 1""")
    r = admin_db.fetchone()
    client.post(f"/requests/{r['id']}/tracking/regenerate", data={"_csrf": csrf(client)})
    assert client.get(f"/t/{r['tracking_token']}").status_code == 404
    admin_db.connection.commit()


def test_fleet_schedule_shows_assigned_trip_and_is_staff_only(client, admin_db):
    admin_db.execute("""SELECT r.request_number, a.planned_start::date AS d, a.vehicle_id FROM assignments a
                        JOIN transport_requests r ON r.id = a.request_id WHERE a.is_active ORDER BY a.id DESC LIMIT 1""")
    r = admin_db.fetchone()
    login(client, "dispatcher@freight.ua")
    html = client.get(f"/fleet/schedule?start={r['d']}&days=3").get_data(as_text=True)
    assert r["request_number"] in html and 'class="g-bar' in html
    with client.session_transaction() as sess:
        sess.clear()
    login(client, "client@freight.ua")
    assert client.get("/fleet/schedule").status_code == 403
