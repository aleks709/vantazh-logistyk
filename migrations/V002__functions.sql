-- =====================================================================
-- V002__functions.sql — допоміжні функції і движок бізнес-правил підбору ТЗ
-- =====================================================================

-- Значення нормативу з planning_params
CREATE OR REPLACE FUNCTION param(p_code VARCHAR) RETURNS NUMERIC
LANGUAGE sql STABLE AS
$$ SELECT value FROM planning_params WHERE code = p_code $$;

CREATE OR REPLACE FUNCTION status_id(p_code VARCHAR) RETURNS SMALLINT
LANGUAGE sql STABLE AS
$$ SELECT id FROM request_statuses WHERE code = p_code $$;

CREATE OR REPLACE FUNCTION app_current_user() RETURNS INT
LANGUAGE sql STABLE AS
$$ SELECT NULLIF(current_setting('app.user_id', TRUE), '')::INT $$;

-- Відстань між містами автошляхами; у межах одного міста — норматив LOCAL_TRIP_KM
CREATE OR REPLACE FUNCTION fn_distance(p_a INT, p_b INT) RETURNS NUMERIC
LANGUAGE sql STABLE AS
$$
SELECT CASE WHEN p_a = p_b THEN param('LOCAL_TRIP_KM')
            ELSE (SELECT km FROM city_distances WHERE city_a = LEAST(p_a, p_b) AND city_b = GREATEST(p_a, p_b))
       END
$$;

-- ---------------------------------------------------------------------
-- Тривалість рейсу (години) з урахуванням режиму праці водія (Регламент ЄС 561/2006):
--   завантаження + кермування + перерви 45 хв після кожних 4,5 год
--   + щоденний відпочинок 11 год після кожних 9 год кермування + розвантаження
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_trip_hours(p_distance_km NUMERIC, p_speed_kmh NUMERIC) RETURNS NUMERIC
LANGUAGE sql STABLE AS
$$
WITH d AS (SELECT p_distance_km / p_speed_kmh AS drive),
x AS (SELECT drive,
             GREATEST(CEIL(drive / param('MAX_DAILY_DRIVING_H')) - 1, 0)                    AS rests,
             GREATEST(CEIL(drive / param('MAX_CONTINUOUS_DRIVING_H')) - 1, 0)               AS stops
      FROM d)
SELECT ROUND(param('LOADING_H') + drive
             + (stops - rests) * param('BREAK_MIN') / 60
             + rests * param('DAILY_REST_H')
             + param('UNLOADING_H'), 2)
FROM x
$$;

-- Місто, у якому перебуватиме ТЗ на момент p_at: пункт розвантаження останнього рейсу або місто базування
CREATE OR REPLACE FUNCTION fn_vehicle_location(p_vehicle_id INT, p_at TIMESTAMPTZ, p_exclude_request INT DEFAULT NULL)
RETURNS INT LANGUAGE sql STABLE AS
$$
SELECT COALESCE(
    (SELECT rt.dest_city_id
       FROM assignments a
       JOIN transport_requests r ON r.id = a.request_id
       JOIN routes rt            ON rt.id = r.route_id
      WHERE a.vehicle_id = p_vehicle_id AND a.is_active
        AND a.planned_end <= p_at
        AND a.request_id IS DISTINCT FROM p_exclude_request
      ORDER BY a.planned_end DESC
      LIMIT 1),
    (SELECT base_city_id FROM vehicles WHERE id = p_vehicle_id))
$$;

-- ---------------------------------------------------------------------
-- Зведені вимоги заявки до транспорту
-- ---------------------------------------------------------------------
CREATE OR REPLACE VIEW v_request_requirements AS
SELECT r.id                                  AS request_id,
       r.pickup_at,
       r.deliver_by,
       rt.origin_city_id,
       rt.dest_city_id,
       rt.distance_km,
       COALESCE(SUM(c.total_weight_kg), 0)   AS total_weight_kg,
       COALESCE(SUM(c.total_volume_m3), 0)   AS total_volume_m3,
       MAX(GREATEST(c.length_m, c.width_m))  AS max_long_side_m,
       MAX(LEAST(c.length_m, c.width_m))     AS max_short_side_m,
       MAX(c.height_m)                       AS max_height_m,
       COALESCE(BOOL_OR(c.temp_min_c IS NOT NULL OR ct.requires_temp_control), FALSE) AS needs_temp,
       MAX(c.temp_min_c)                     AS temp_low_c,
       MIN(c.temp_max_c)                     AS temp_high_c,
       COALESCE(BOOL_OR(ct.is_hazardous OR c.adr_class IS NOT NULL), FALSE)          AS needs_adr,
       COALESCE(BOOL_OR(c.is_fragile), FALSE) AS has_fragile,
       COUNT(c.id)                           AS cargo_items,
       (SELECT COALESCE(array_agg(e.code ORDER BY e.id), '{}')
          FROM request_equipment re JOIN equipment e ON e.id = re.equipment_id
         WHERE re.request_id = r.id)          AS required_equipment
FROM transport_requests r
JOIN routes rt           ON rt.id = r.route_id
LEFT JOIN cargos c       ON c.request_id = r.id
LEFT JOIN cargo_types ct ON ct.id = c.cargo_type_id
GROUP BY r.id, rt.origin_city_id, rt.dest_city_id, rt.distance_km;

-- ---------------------------------------------------------------------
-- fn_evaluate_rules — результат кожного правила для кожного ТЗ (двоетапний множинний алгоритм)
--   Етап 1: правила рівня ТИПУ ТЗ — один раз на тип.
--   Етап 2: правила рівня конкретного ТЗ — стан, обладнання, місцеперебування, подача, зайнятість.
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_evaluate_rules(p_request_id INT, p_vehicle_id INT DEFAULT NULL)
RETURNS TABLE (
    vehicle_id      INT,
    from_city_id    INT,           -- звідки ТЗ поїде на подачу
    approach_km     NUMERIC,       -- порожній пробіг до місця завантаження
    planned_start   TIMESTAMPTZ,   -- виїзд на подачу
    planned_end     TIMESTAMPTZ,   -- завершення розвантаження
    floor_m2        NUMERIC,       -- потрібна площа підлоги з урахуванням штабелювання
    ldm             NUMERIC,       -- завантажувальні метри
    r_status        BOOLEAN,
    r_capacity      BOOLEAN,
    r_volume        BOOLEAN,
    r_floor         BOOLEAN,
    r_dimensions    BOOLEAN,
    r_body          BOOLEAN,
    r_temperature   BOOLEAN,
    r_adr           BOOLEAN,
    r_deadline      BOOLEAN,
    r_equipment     BOOLEAN,
    r_available     BOOLEAN
)
LANGUAGE sql STABLE
SET jit = off      -- короткий запит: JIT-компіляція коштує більше, ніж дає
AS
$$
WITH req AS (
    SELECT * FROM v_request_requirements WHERE request_id = p_request_id
),
-- нормативи читаються один раз (а не у кожному рядку)
prm AS (
    SELECT MAX(value) FILTER (WHERE code = 'LOADING_H')                AS loading_h,
           MAX(value) FILTER (WHERE code = 'UNLOADING_H')              AS unloading_h,
           MAX(value) FILTER (WHERE code = 'MAX_CONTINUOUS_DRIVING_H') AS cont_h,
           MAX(value) FILTER (WHERE code = 'BREAK_MIN')                AS break_min,
           MAX(value) FILTER (WHERE code = 'MAX_DAILY_DRIVING_H')      AS daily_h,
           MAX(value) FILTER (WHERE code = 'DAILY_REST_H')             AS rest_h,
           MAX(value) FILTER (WHERE code = 'LOCAL_TRIP_KM')            AS local_km,
           MAX(value) FILTER (WHERE code = 'FLOOR_FILL_FACTOR')        AS fill
    FROM planning_params
),
-- ===== Етап 1: правила рівня типу ТЗ (один рядок на тип) =====
-- MATERIALIZED: без цього планувальник вбудовує CTE і перевіряє правила типу для кожного ТЗ, а не для кожного типу
type_check AS MATERIALIZED (
    SELECT vt.id AS vehicle_type_id, vt.avg_speed_kmh,
           fl.floor_m2,
           fl.floor_m2 / vt.inner_width_m                                     AS ldm,
           th.trip_h,
           vt.max_weight_kg >= req.total_weight_kg                            AS r_capacity,
           vt.max_volume_m3 >= req.total_volume_m3                            AS r_volume,
           fl.floor_m2 <= vt.inner_length_m * vt.inner_width_m * prm.fill     AS r_floor,
           NOT EXISTS (SELECT 1 FROM cargos c WHERE c.request_id = p_request_id
                 AND NOT (GREATEST(c.length_m, c.width_m) <= GREATEST(vt.inner_length_m, vt.inner_width_m)
                      AND LEAST(c.length_m, c.width_m)    <= LEAST(vt.inner_length_m, vt.inner_width_m)
                      AND c.height_m <= vt.inner_height_m))                   AS r_dimensions,
           NOT EXISTS (SELECT 1 FROM cargos c WHERE c.request_id = p_request_id
                 AND NOT EXISTS (SELECT 1 FROM body_cargo_compatibility b
                                 WHERE b.body_type_id = vt.body_type_id
                                   AND b.cargo_type_id = c.cargo_type_id))    AS r_body,
           CASE WHEN NOT req.needs_temp THEN TRUE
                WHEN req.temp_low_c IS NOT NULL AND req.temp_low_c > req.temp_high_c THEN FALSE
                WHEN NOT vt.is_refrigerated THEN FALSE
                WHEN req.temp_low_c IS NULL THEN TRUE
                ELSE vt.temp_min_c <= req.temp_high_c AND vt.temp_max_c >= req.temp_low_c
           END                                                                AS r_temperature,
           NOT req.needs_adr OR vt.adr_allowed                                AS r_adr,
           req.pickup_at + make_interval(secs => th.trip_h * 3600) <= req.deliver_by AS r_deadline
    FROM vehicle_types vt
    CROSS JOIN req CROSS JOIN prm
    -- площа підлоги: стоси = ⌈кількість / ярусів⌉, ярусів = min(дозволено, скільки вміщується за висотою)
    CROSS JOIN LATERAL (
        SELECT COALESCE(SUM(CEIL(c.quantity::NUMERIC /
                   CASE WHEN NOT c.is_stackable THEN 1
                        ELSE GREATEST(1, LEAST(c.max_stack_layers, FLOOR(vt.inner_height_m / c.height_m)))
                   END) * c.length_m * c.width_m), 0) AS floor_m2
        FROM cargos c WHERE c.request_id = p_request_id) fl
    -- тривалість рейсу за режимом праці водія (та сама формула, що й fn_trip_hours)
    CROSS JOIN LATERAL (
        SELECT ROUND(prm.loading_h + d.drive
                     + (GREATEST(CEIL(d.drive / prm.cont_h) - 1, 0) - GREATEST(CEIL(d.drive / prm.daily_h) - 1, 0)) * prm.break_min / 60
                     + GREATEST(CEIL(d.drive / prm.daily_h) - 1, 0) * prm.rest_h
                     + prm.unloading_h, 2) AS trip_h
        FROM (SELECT req.distance_km / vt.avg_speed_kmh AS drive) d) th
),
-- ===== Етап 2: правила рівня конкретного ТЗ =====
-- останній рейс кожного ТЗ до моменту подачі — один прохід по призначеннях (DISTINCT ON + хеш-з’єднання)
last_trip AS MATERIALIZED (
    SELECT DISTINCT ON (a.vehicle_id) a.vehicle_id, rt.dest_city_id
    FROM assignments a
    JOIN transport_requests r ON r.id = a.request_id
    JOIN routes rt            ON rt.id = r.route_id
    CROSS JOIN req
    WHERE a.is_active AND a.planned_end <= req.pickup_at AND a.request_id <> p_request_id
      AND (p_vehicle_id IS NULL OR a.vehicle_id = p_vehicle_id)
    ORDER BY a.vehicle_id, a.planned_end DESC
),
-- призначення, що можуть перетнутися з вікном рейсу (подача ≤ 2 доби, рейс ≤ 7 діб)
busy AS MATERIALIZED (
    SELECT a.vehicle_id, tstzrange(a.planned_start, a.planned_end, '[)') AS span
    FROM assignments a CROSS JOIN req
    WHERE a.is_active AND a.request_id <> p_request_id
      AND a.planned_end > req.pickup_at - interval '2 days' AND a.planned_start < req.pickup_at + interval '7 days'
),
-- ТЗ, що мають УСЕ потрібне обладнання (реляційне ділення через GROUP BY … HAVING)
eq_need AS MATERIALIZED (SELECT equipment_id FROM request_equipment WHERE request_id = p_request_id),
eq_ok AS MATERIALIZED (
    SELECT ve.vehicle_id FROM vehicle_equipment ve JOIN eq_need n ON n.equipment_id = ve.equipment_id
    GROUP BY ve.vehicle_id HAVING COUNT(*) = (SELECT COUNT(*) FROM eq_need)
),
veh AS (
    SELECT v.id, v.status, tc.*, COALESCE(lt.dest_city_id, v.base_city_id) AS from_city
    FROM vehicles v
    JOIN type_check tc     ON tc.vehicle_type_id = v.vehicle_type_id
    LEFT JOIN last_trip lt ON lt.vehicle_id = v.id
    WHERE v.status <> 'decommissioned'
      AND (p_vehicle_id IS NULL OR v.id = p_vehicle_id)
),
win AS (
    SELECT veh.*, ap.km AS approach_km,
           req.pickup_at - make_interval(secs => ap.km / veh.avg_speed_kmh * 3600) AS w_start,
           req.pickup_at + make_interval(secs => veh.trip_h * 3600)                AS w_end
    FROM veh CROSS JOIN req CROSS JOIN prm
    LEFT JOIN city_distances cd ON cd.city_a = LEAST(veh.from_city, req.origin_city_id)
                               AND cd.city_b = GREATEST(veh.from_city, req.origin_city_id)
    CROSS JOIN LATERAL (SELECT CASE WHEN veh.from_city = req.origin_city_id THEN prm.local_km ELSE cd.km END AS km) ap
)
SELECT w.id, w.from_city, w.approach_km, w.w_start, w.w_end, ROUND(w.floor_m2, 2), ROUND(w.ldm, 2),
       w.status = 'active',
       w.r_capacity, w.r_volume, w.r_floor, w.r_dimensions, w.r_body, w.r_temperature, w.r_adr, w.r_deadline,
       NOT EXISTS (SELECT 1 FROM eq_need) OR w.id IN (SELECT vehicle_id FROM eq_ok),
       NOT EXISTS (SELECT 1 FROM busy b
                   WHERE b.vehicle_id = w.id AND b.span && tstzrange(w.w_start, w.w_end, '[)'))
FROM win w;
$$;

-- ---------------------------------------------------------------------
-- fn_match_vehicles — усі ТЗ з причинами відмови та рейтингом придатних
--   рейтинг: мінімальна вартість (подача + рейс) → максимальне завантаження
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_match_vehicles(p_request_id INT)
RETURNS TABLE (
    vehicle_id       INT,
    plate_number     VARCHAR,
    brand_model      VARCHAR,
    type_name        VARCHAR,
    body_name        VARCHAR,
    from_city        VARCHAR,
    approach_km      NUMERIC,
    planned_start    TIMESTAMPTZ,
    planned_end      TIMESTAMPTZ,
    max_weight_kg    NUMERIC,
    max_volume_m3    NUMERIC,
    weight_util_pct  NUMERIC,
    floor_util_pct   NUMERIC,
    ldm              NUMERIC,
    route_cost       NUMERIC,
    approach_cost    NUMERIC,
    estimated_cost   NUMERIC,
    is_suitable      BOOLEAN,
    failed_rules     TEXT[],
    rank_no          INT
)
LANGUAGE sql STABLE
SET jit = off
AS
$$
WITH ev  AS (SELECT * FROM fn_evaluate_rules(p_request_id)),
req AS (SELECT * FROM v_request_requirements WHERE request_id = p_request_id),
en  AS (SELECT bool_or(is_enabled) FILTER (WHERE code = 'STATUS')      AS st,  bool_or(is_enabled) FILTER (WHERE code = 'CAPACITY')    AS cap,
                bool_or(is_enabled) FILTER (WHERE code = 'VOLUME')      AS vol, bool_or(is_enabled) FILTER (WHERE code = 'FLOOR')       AS flr,
                bool_or(is_enabled) FILTER (WHERE code = 'DIMENSIONS')  AS dim, bool_or(is_enabled) FILTER (WHERE code = 'BODY')        AS bod,
                bool_or(is_enabled) FILTER (WHERE code = 'TEMPERATURE') AS tmp, bool_or(is_enabled) FILTER (WHERE code = 'ADR')         AS adr,
                bool_or(is_enabled) FILTER (WHERE code = 'DEADLINE')    AS ddl, bool_or(is_enabled) FILTER (WHERE code = 'EQUIPMENT')   AS eqp,
                bool_or(is_enabled) FILTER (WHERE code = 'AVAILABILITY') AS av
         FROM match_rules),
f AS (
    SELECT ev.*,
           ARRAY_REMOVE(ARRAY[
               CASE WHEN en.st  AND NOT ev.r_status      THEN 'STATUS' END,
               CASE WHEN en.cap AND NOT ev.r_capacity    THEN 'CAPACITY' END,
               CASE WHEN en.vol AND NOT ev.r_volume      THEN 'VOLUME' END,
               CASE WHEN en.flr AND NOT ev.r_floor       THEN 'FLOOR' END,
               CASE WHEN en.dim AND NOT ev.r_dimensions  THEN 'DIMENSIONS' END,
               CASE WHEN en.bod AND NOT ev.r_body        THEN 'BODY' END,
               CASE WHEN en.tmp AND NOT ev.r_temperature THEN 'TEMPERATURE' END,
               CASE WHEN en.adr AND NOT ev.r_adr         THEN 'ADR' END,
               CASE WHEN en.ddl AND NOT ev.r_deadline    THEN 'DEADLINE' END,
               CASE WHEN en.eqp AND NOT ev.r_equipment   THEN 'EQUIPMENT' END,
               CASE WHEN en.av  AND NOT ev.r_available   THEN 'AVAILABILITY' END
           ], NULL) AS rules
    FROM ev CROSS JOIN en
),
scored AS (
    SELECT f.*, v.plate_number, v.brand_model, vt.name AS type_name, bt.name AS body_name, c.name AS from_city_name,
           vt.max_weight_kg, vt.max_volume_m3, vt.inner_length_m, vt.inner_width_m, vt.cost_per_km,
           req.distance_km, req.total_weight_kg,
           CARDINALITY(f.rules) = 0 AS ok
    FROM f
    JOIN vehicles v       ON v.id = f.vehicle_id
    JOIN vehicle_types vt ON vt.id = v.vehicle_type_id
    JOIN body_types bt    ON bt.id = vt.body_type_id
    JOIN cities c         ON c.id = f.from_city_id
    CROSS JOIN req
)
SELECT s.vehicle_id, s.plate_number, s.brand_model, s.type_name, s.body_name, s.from_city_name,
       s.approach_km, s.planned_start, s.planned_end,
       s.max_weight_kg, s.max_volume_m3,
       ROUND(100 * s.total_weight_kg / s.max_weight_kg, 1),
       ROUND(100 * s.floor_m2 / (s.inner_length_m * s.inner_width_m), 1),
       s.ldm,
       ROUND(s.distance_km * s.cost_per_km, 2),
       ROUND(s.approach_km * s.cost_per_km, 2),
       ROUND((s.distance_km + s.approach_km) * s.cost_per_km, 2),
       s.ok, s.rules,
       (CASE WHEN s.ok THEN ROW_NUMBER() OVER (PARTITION BY s.ok
             ORDER BY (s.distance_km + s.approach_km) * s.cost_per_km,
                      s.total_weight_kg / s.max_weight_kg DESC, s.vehicle_id) END)::INT AS rank_no
FROM scored s
ORDER BY s.ok DESC, rank_no, CARDINALITY(s.rules), s.vehicle_id;
$$;

-- ---------------------------------------------------------------------
-- fn_match_drivers — водії для пари «заявка + ТЗ» у часовому вікні рейсу
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_match_drivers(p_request_id INT, p_vehicle_id INT)
RETURNS TABLE (
    driver_id        INT,
    full_name        VARCHAR,
    phone            VARCHAR,
    experience_years SMALLINT,
    is_suitable      BOOLEAN,
    failed_rules     TEXT[]
)
LANGUAGE sql STABLE
SET jit = off
AS
$$
WITH w AS (SELECT * FROM fn_evaluate_rules(p_request_id, p_vehicle_id)),
req AS (SELECT * FROM v_request_requirements WHERE request_id = p_request_id),
vt  AS (SELECT vt.* FROM vehicles v JOIN vehicle_types vt ON vt.id = v.vehicle_type_id WHERE v.id = p_vehicle_id),
chk AS (
    SELECT d.id, d.full_name, d.phone, d.experience_years,
           ARRAY_REMOVE(ARRAY[
             CASE WHEN NOT d.is_active THEN 'INACTIVE' END,
             CASE WHEN NOT EXISTS (SELECT 1 FROM driver_licenses dl
                                   WHERE dl.driver_id = d.id AND dl.category_code = vt.required_license)
                  THEN 'LICENSE' END,
             CASE WHEN d.license_valid_until < w.planned_end::date THEN 'LICENSE_EXPIRED' END,
             CASE WHEN req.needs_adr AND (d.adr_certificate_until IS NULL OR d.adr_certificate_until < w.planned_end::date)
                  THEN 'ADR_CERT' END,
             CASE WHEN EXISTS (SELECT 1 FROM driver_unavailability u
                               WHERE u.driver_id = d.id
                                 AND tstzrange(u.date_from::timestamptz, (u.date_to + 1)::timestamptz, '[)')
                                     && tstzrange(w.planned_start, w.planned_end, '[)'))
                  THEN 'UNAVAILABLE' END,
             CASE WHEN EXISTS (SELECT 1 FROM assignments a
                               WHERE a.driver_id = d.id AND a.is_active AND a.request_id <> p_request_id
                                 AND tstzrange(a.planned_start, a.planned_end, '[)') && tstzrange(w.planned_start, w.planned_end, '[)'))
                  THEN 'BUSY'
                  -- щоденний відпочинок між рейсами (не менше DAILY_REST_H)
                  WHEN EXISTS (SELECT 1 FROM assignments a
                               WHERE a.driver_id = d.id AND a.is_active AND a.request_id <> p_request_id
                                 AND tstzrange(a.planned_start, a.planned_end, '[)')
                                     && tstzrange(w.planned_start - make_interval(hours => param('DAILY_REST_H')::INT),
                                                  w.planned_end   + make_interval(hours => param('DAILY_REST_H')::INT), '[)'))
                  THEN 'REST' END
           ], NULL) AS rules
    FROM drivers d CROSS JOIN w CROSS JOIN req CROSS JOIN vt
)
SELECT id, full_name, phone, experience_years, CARDINALITY(rules) = 0, rules
FROM chk
ORDER BY CARDINALITY(rules) = 0 DESC, CARDINALITY(rules), experience_years DESC, id;
$$;

-- ---------------------------------------------------------------------
-- fn_auto_assign — призначення найкращого ТЗ, для якого є вільний водій
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_auto_assign(p_request_id INT, p_user_id INT)
RETURNS INT LANGUAGE plpgsql AS
$$
DECLARE
    v_vehicle INT;
    v_driver  INT;
    v_id      INT;
BEGIN
    FOR v_vehicle IN SELECT m.vehicle_id FROM fn_match_vehicles(p_request_id) m
                     WHERE m.is_suitable ORDER BY m.rank_no
    LOOP
        SELECT d.driver_id INTO v_driver FROM fn_match_drivers(p_request_id, v_vehicle) d
        WHERE d.is_suitable LIMIT 1;
        IF v_driver IS NOT NULL THEN
            INSERT INTO assignments (request_id, vehicle_id, driver_id, assigned_by)
            VALUES (p_request_id, v_vehicle, v_driver, p_user_id)
            RETURNING id INTO v_id;
            RETURN v_id;
        END IF;
    END LOOP;
    RAISE EXCEPTION 'Немає вільної пари «ТЗ + водій», що задовольняє всі правила для цієї заявки'
        USING ERRCODE = 'P0001';
END;
$$;

-- ---------------------------------------------------------------------
-- fn_change_status — зміна статусу з фіксацією автора і коментаря
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION fn_change_status(p_request_id INT, p_status_code VARCHAR, p_user_id INT, p_comment VARCHAR DEFAULT NULL)
RETURNS VOID LANGUAGE plpgsql AS
$$
BEGIN
    PERFORM set_config('app.user_id', p_user_id::text, TRUE);
    PERFORM set_config('app.status_comment', COALESCE(p_comment, ''), TRUE);
    UPDATE transport_requests SET status_id = status_id(p_status_code) WHERE id = p_request_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Заявку % не знайдено', p_request_id;
    END IF;
    PERFORM set_config('app.status_comment', '', TRUE);
END;
$$;
