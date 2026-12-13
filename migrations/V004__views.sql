-- =====================================================================
-- V004__views.sql — представлення для інтерфейсу та звітів
-- =====================================================================

CREATE OR REPLACE VIEW v_requests_full AS
SELECT r.id, r.request_number, r.pickup_at, r.deliver_by, r.created_at, r.updated_at, r.special_conditions,
       s.id AS status_id, s.code AS status_code, s.name AS status_name, s.sort_order AS status_order, s.is_final,
       u.id AS client_id, u.full_name AS client_name, u.company AS client_company,
       rt.id AS route_id, oc.name AS origin_city, rt.origin_address, dc.name AS dest_city, rt.dest_address,
       rt.distance_km, rt.origin_city_id, rt.dest_city_id,
       rq.total_weight_kg, rq.total_volume_m3, rq.cargo_items, rq.needs_temp, rq.needs_adr, rq.has_fragile,
       rq.required_equipment,
       (SELECT string_agg(DISTINCT ct.name, ', ')
          FROM cargos c JOIN cargo_types ct ON ct.id = c.cargo_type_id WHERE c.request_id = r.id) AS cargo_types,
       (SELECT string_agg(c.description, '; ' ORDER BY c.id) FROM cargos c WHERE c.request_id = r.id) AS cargo_summary,
       a.id AS assignment_id, a.planned_start, a.planned_end, a.approach_km,
       v.id AS vehicle_id, v.plate_number, d.id AS driver_id, d.full_name AS driver_name, d.phone AS driver_phone
FROM transport_requests r
JOIN request_statuses s        ON s.id = r.status_id
JOIN users u                   ON u.id = r.client_id
JOIN routes rt                 ON rt.id = r.route_id
JOIN cities oc                 ON oc.id = rt.origin_city_id
JOIN cities dc                 ON dc.id = rt.dest_city_id
JOIN v_request_requirements rq ON rq.request_id = r.id
LEFT JOIN assignments a        ON a.request_id = r.id AND a.is_active
LEFT JOIN vehicles v           ON v.id = a.vehicle_id
LEFT JOIN drivers d            ON d.id = a.driver_id;

CREATE OR REPLACE VIEW v_vehicles_full AS
SELECT v.id, v.plate_number, v.brand_model, v.manufacture_year, v.vin, v.mileage_km, v.status, v.notes,
       v.base_city_id, bc.name AS base_city,
       vt.id AS vehicle_type_id, vt.name AS type_name, bt.id AS body_type_id, bt.code AS body_code, bt.name AS body_name,
       vt.max_weight_kg, vt.max_volume_m3, vt.inner_length_m, vt.inner_width_m, vt.inner_height_m,
       vt.is_refrigerated, vt.temp_min_c, vt.temp_max_c, vt.adr_allowed, vt.cost_per_km, vt.avg_speed_kmh,
       vt.required_license,
       (SELECT COALESCE(array_agg(e.name ORDER BY e.id), '{}') FROM vehicle_equipment ve
          JOIN equipment e ON e.id = ve.equipment_id WHERE ve.vehicle_id = v.id) AS equipment,
       (SELECT r.request_number FROM assignments a JOIN transport_requests r ON r.id = a.request_id
         WHERE a.vehicle_id = v.id AND a.is_active AND now() <@ tstzrange(a.planned_start, a.planned_end, '[)')
         LIMIT 1) AS busy_now_with,
       (SELECT MIN(a.planned_start) FROM assignments a
         WHERE a.vehicle_id = v.id AND a.is_active AND a.planned_start > now()) AS next_trip_at,
       (SELECT c.name FROM cities c WHERE c.id = fn_vehicle_location(v.id, now())) AS current_city
FROM vehicles v
JOIN vehicle_types vt ON vt.id = v.vehicle_type_id
JOIN body_types bt    ON bt.id = vt.body_type_id
JOIN cities bc        ON bc.id = v.base_city_id;

CREATE OR REPLACE VIEW v_drivers_full AS
SELECT d.*,
       (SELECT string_agg(category_code, ', ' ORDER BY category_code) FROM driver_licenses WHERE driver_id = d.id) AS categories,
       (SELECT r.request_number FROM assignments a JOIN transport_requests r ON r.id = a.request_id
         WHERE a.driver_id = d.id AND a.is_active AND now() <@ tstzrange(a.planned_start, a.planned_end, '[)')
         LIMIT 1) AS busy_now_with,
       (SELECT u.reason FROM driver_unavailability u
         WHERE u.driver_id = d.id AND CURRENT_DATE BETWEEN u.date_from AND u.date_to LIMIT 1) AS absent_today,
       (SELECT MIN(a.planned_start) FROM assignments a
         WHERE a.driver_id = d.id AND a.is_active AND a.planned_start > now()) AS next_trip_at,
       (SELECT COUNT(*) FROM assignments a JOIN transport_requests r ON r.id = a.request_id
         WHERE a.driver_id = d.id AND a.is_active AND r.status_id = status_id('DONE')) AS trips_done,
       CASE WHEN NOT d.is_active THEN 'inactive'
            WHEN EXISTS (SELECT 1 FROM driver_unavailability u
                          WHERE u.driver_id = d.id AND CURRENT_DATE BETWEEN u.date_from AND u.date_to) THEN 'absent'
            WHEN EXISTS (SELECT 1 FROM assignments a
                          WHERE a.driver_id = d.id AND a.is_active
                            AND now() <@ tstzrange(a.planned_start, a.planned_end, '[)')) THEN 'busy'
            ELSE 'free' END AS state
FROM drivers d;

CREATE OR REPLACE VIEW v_completed_trips AS
SELECT r.id AS request_id, r.request_number, u.full_name AS client_name, u.company AS client_company,
       oc.name AS origin_city, dc.name AS dest_city, rt.distance_km, a.approach_km,
       v.id AS vehicle_id, v.plate_number, d.id AS driver_id, d.full_name AS driver_name,
       r.pickup_at, r.deliver_by, a.actual_start, a.actual_end,
       a.actual_end <= r.deliver_by AS on_time,
       rq.total_weight_kg,
       ROUND((rt.distance_km + a.approach_km) * vt.cost_per_km, 2) AS cost
FROM transport_requests r
JOIN assignments a     ON a.request_id = r.id AND a.is_active
JOIN vehicles v        ON v.id = a.vehicle_id
JOIN vehicle_types vt  ON vt.id = v.vehicle_type_id
JOIN drivers d         ON d.id = a.driver_id
JOIN users u           ON u.id = r.client_id
JOIN routes rt         ON rt.id = r.route_id
JOIN cities oc         ON oc.id = rt.origin_city_id
JOIN cities dc         ON dc.id = rt.dest_city_id
JOIN v_request_requirements rq ON rq.request_id = r.id
WHERE r.status_id = status_id('DONE');

CREATE OR REPLACE VIEW v_vehicle_usage AS
SELECT v.id AS vehicle_id, v.plate_number, v.brand_model, vt.name AS type_name,
       COUNT(t.request_id)                                     AS trips_done,
       COALESCE(SUM(t.distance_km + t.approach_km), 0)         AS total_km,
       COALESCE(SUM(t.approach_km), 0)                         AS empty_km,
       ROUND(100 * COALESCE(SUM(t.approach_km), 0) / NULLIF(SUM(t.distance_km + t.approach_km), 0), 1) AS empty_share_pct,
       COALESCE(SUM(t.total_weight_kg), 0)                     AS total_weight_kg,
       COALESCE(SUM(t.cost), 0)                                AS total_revenue,
       ROUND(AVG(100 * t.total_weight_kg / vt.max_weight_kg), 1) AS avg_load_pct,
       MAX(t.actual_end)                                       AS last_trip_at
FROM vehicles v
JOIN vehicle_types vt ON vt.id = v.vehicle_type_id
LEFT JOIN v_completed_trips t ON t.vehicle_id = v.id
GROUP BY v.id, vt.name, vt.max_weight_kg;

-- Помісячна статистика для головної сторінки
CREATE OR REPLACE VIEW v_monthly_stats AS
SELECT date_trunc('month', actual_end)::date AS month,
       COUNT(*)                               AS trips,
       SUM(cost)                              AS revenue,
       SUM(distance_km + approach_km)         AS km,
       ROUND(100.0 * COUNT(*) FILTER (WHERE on_time) / COUNT(*), 1) AS on_time_pct,
       ROUND(100 * SUM(approach_km) / NULLIF(SUM(distance_km + approach_km), 0), 1) AS empty_share_pct
FROM v_completed_trips
GROUP BY 1;

CREATE OR REPLACE VIEW v_status_summary AS
SELECT s.id, s.code, s.name, s.sort_order, COUNT(r.id) AS cnt
FROM request_statuses s
LEFT JOIN transport_requests r ON r.status_id = s.id
GROUP BY s.id ORDER BY s.sort_order;
