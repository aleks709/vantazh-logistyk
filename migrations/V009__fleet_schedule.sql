-- =====================================================================
-- V009. Діаграма Ганта завантаженості автопарку
--   v_fleet_schedule — усі рейси як часові відрізки: подача (порожній пробіг) + рейс з вантажем
--   fn_fleet_load    — завантаженість кожного ТЗ за довільне вікно часу: зайняті години,
--                      % використання і найдовше вільне вікно. Рахується на мультидіапазонах
--                      (tstzmultirange, PostgreSQL 14+): вікно мінус об'єднання зайнятих інтервалів.
-- =====================================================================

-- Відрізок зайнятості ТЗ: від виїзду на подачу до фактичного (або планового) завершення.
-- Якщо рейс затягнувся, фактичний кінець довший за плановий — машина реально зайнята довше.
CREATE OR REPLACE FUNCTION fn_assignment_span(a assignments) RETURNS tstzrange
LANGUAGE sql IMMUTABLE AS $$
    SELECT tstzrange(a.planned_start, GREATEST(a.planned_end, COALESCE(a.actual_end, a.planned_end)), '[)')
$$;

CREATE OR REPLACE VIEW v_fleet_schedule AS
SELECT a.id                     AS assignment_id,
       a.vehicle_id,
       a.driver_id,
       r.id                     AS request_id,
       r.request_number,
       s.code                   AS status_code,
       s.name                   AS status_name,
       oc.name                  AS origin_city,
       dc.name                  AS dest_city,
       d.full_name              AS driver_name,
       a.approach_km,
       lower(fn_assignment_span(a))                        AS span_start,
       upper(fn_assignment_span(a))                        AS span_end,
       -- межа між подачею і рейсом з вантажем; не раніше початку і не пізніше кінця відрізка
       LEAST(GREATEST(r.pickup_at, a.planned_start), upper(fn_assignment_span(a))) AS load_start,
       (a.actual_end IS NOT NULL AND a.actual_end > r.deliver_by) AS is_late
FROM assignments a
JOIN transport_requests r ON r.id = a.request_id
JOIN request_statuses  s ON s.id = r.status_id
JOIN routes           rt ON rt.id = r.route_id
JOIN cities           oc ON oc.id = rt.origin_city_id
JOIN cities           dc ON dc.id = rt.dest_city_id
JOIN drivers           d ON d.id = a.driver_id
WHERE a.is_active;

-- Завантаженість автопарку у вікні [p_from, p_to)
CREATE OR REPLACE FUNCTION fn_fleet_load(p_from TIMESTAMPTZ, p_to TIMESTAMPTZ)
RETURNS TABLE (
    vehicle_id        INT,
    trips             INT,
    busy_hours        NUMERIC,
    available_hours   NUMERIC,
    utilization_pct   NUMERIC,
    longest_free_from TIMESTAMPTZ,
    longest_free_to   TIMESTAMPTZ,
    longest_free_h    NUMERIC
)
LANGUAGE sql STABLE
SET jit = off
AS $$
    WITH win AS MATERIALIZED (
        SELECT tstzrange(p_from, p_to, '[)') AS w,
               EXTRACT(EPOCH FROM p_to - p_from) / 3600.0 AS h
    ),
    busy AS (                              -- об'єднання зайнятих відрізків, обрізаних вікном
        SELECT a.vehicle_id,
               range_agg(fn_assignment_span(a) * win.w) AS mr,
               COUNT(*)::INT AS trips
        FROM assignments a, win
        WHERE a.is_active AND fn_assignment_span(a) && win.w
        GROUP BY a.vehicle_id
    ),
    per_vehicle AS (
        SELECT v.id,
               v.status,
               COALESCE(b.trips, 0) AS trips,
               COALESCE(b.mr, '{}'::tstzmultirange) AS busy_mr,
               -- ТЗ на обслуговуванні недоступне на все вікно
               CASE WHEN v.status = 'active'
                    THEN tstzmultirange(win.w) - COALESCE(b.mr, '{}'::tstzmultirange)
                    ELSE '{}'::tstzmultirange END AS free_mr,
               win.h
        FROM vehicles v
        CROSS JOIN win
        LEFT JOIN busy b ON b.vehicle_id = v.id
        WHERE v.status <> 'decommissioned'
    )
    SELECT pv.id,
           pv.trips,
           ROUND(bh.hours, 1),
           ROUND(CASE WHEN pv.status = 'active' THEN pv.h ELSE 0 END, 1),
           CASE WHEN pv.status = 'active' THEN ROUND(100 * bh.hours / NULLIF(pv.h, 0), 1) END,
           lower(lf.r), upper(lf.r),
           ROUND(EXTRACT(EPOCH FROM upper(lf.r) - lower(lf.r)) / 3600.0, 1)
    FROM per_vehicle pv
    CROSS JOIN LATERAL (
        SELECT COALESCE(SUM(EXTRACT(EPOCH FROM upper(x) - lower(x))), 0) / 3600.0 AS hours
        FROM unnest(pv.busy_mr) AS x
    ) bh
    LEFT JOIN LATERAL (
        SELECT x AS r FROM unnest(pv.free_mr) AS x
        ORDER BY upper(x) - lower(x) DESC, lower(x)
        LIMIT 1
    ) lf ON TRUE
$$;

COMMENT ON FUNCTION fn_fleet_load(TIMESTAMPTZ, TIMESTAMPTZ) IS
    'Завантаженість ТЗ у вікні: зайняті години, % використання, найдовше вільне вікно (через tstzmultirange)';

GRANT SELECT ON v_fleet_schedule TO freight_app, freight_report;
GRANT EXECUTE ON FUNCTION fn_fleet_load(TIMESTAMPTZ, TIMESTAMPTZ) TO freight_app, freight_report;
GRANT EXECUTE ON FUNCTION fn_assignment_span(assignments) TO freight_app, freight_report;
