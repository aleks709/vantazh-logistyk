-- =====================================================================
-- V008__tracking.sql — відстеження вантажу за посиланням для отримувача
-- Кожна заявка отримує секретний токен (122 випадкові біти). Сторінка /t/<токен> відкривається
-- без входу в систему і показує лише безпечні дані з представлень v_tracking і v_tracking_events:
-- без вартості, контактів клієнта, адреси завантаження і коментарів диспетчерів.
-- =====================================================================
ALTER TABLE transport_requests
    ADD COLUMN tracking_token CHAR(32) NOT NULL UNIQUE
        DEFAULT replace(gen_random_uuid()::text, '-', '');   -- для наявних рядків — окреме значення кожному
COMMENT ON COLUMN transport_requests.tracking_token IS 'Секретний токен публічного посилання для відстеження';

-- Новий токен (старе посилання перестає працювати)
CREATE OR REPLACE FUNCTION fn_regenerate_tracking_token(p_request_id INT) RETURNS CHAR(32)
LANGUAGE sql AS
$$
UPDATE transport_requests SET tracking_token = replace(gen_random_uuid()::text, '-', '')
 WHERE id = p_request_id
RETURNING tracking_token
$$;

-- Публічні дані заявки. Прогрес рейсу оцінюється за часом: частка вікна «початок рейсу → розрахункове завершення»
CREATE OR REPLACE VIEW v_tracking AS
SELECT r.tracking_token, r.request_number,
       s.code AS status_code, s.name AS status_name,
       oc.name AS origin_city, oc.lat AS origin_lat, oc.lon AS origin_lon,
       dc.name AS dest_city, dc.lat AS dest_lat, dc.lon AS dest_lon, rt.dest_address,
       rt.distance_km, r.pickup_at, r.deliver_by,
       rq.total_weight_kg, rq.cargo_items, rq.needs_temp, rq.temp_low_c, rq.temp_high_c,
       v.plate_number, split_part(d.full_name, ' ', 2) AS driver_first_name,
       a.planned_end AS eta, a.actual_start, a.actual_end,
       CASE WHEN s.code = 'DONE' THEN 100
            WHEN s.code = 'IN_TRANSIT' THEN
                 ROUND(LEAST(97, GREATEST(1, 100 * EXTRACT(EPOCH FROM now() - COALESCE(a.actual_start, r.pickup_at))
                       / NULLIF(EXTRACT(EPOCH FROM a.planned_end - COALESCE(a.actual_start, r.pickup_at)), 0))))
            ELSE 0 END AS progress_pct
FROM transport_requests r
JOIN request_statuses s        ON s.id = r.status_id
JOIN routes rt                 ON rt.id = r.route_id
JOIN cities oc                 ON oc.id = rt.origin_city_id
JOIN cities dc                 ON dc.id = rt.dest_city_id
JOIN v_request_requirements rq ON rq.request_id = r.id
LEFT JOIN assignments a        ON a.request_id = r.id AND a.is_active
LEFT JOIN vehicles v           ON v.id = a.vehicle_id
LEFT JOIN drivers d            ON d.id = a.driver_id;

-- Публічна хронологія: лише статуси і час, без авторів і коментарів
CREATE OR REPLACE VIEW v_tracking_events AS
SELECT r.tracking_token, s.code AS status_code, s.name AS status_name, h.changed_at
FROM status_history h
JOIN transport_requests r ON r.id = h.request_id
JOIN request_statuses s   ON s.id = h.new_status_id;

GRANT SELECT ON v_tracking, v_tracking_events TO freight_app;
GRANT EXECUTE ON FUNCTION fn_regenerate_tracking_token(INT) TO freight_app;
