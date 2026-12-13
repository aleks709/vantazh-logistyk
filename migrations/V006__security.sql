-- run-as: superuser
-- =====================================================================
-- V006__security.sql — ролі СКБД і розмежування прав (принцип найменших привілеїв)
--   freight_app     — обліковий запис вебзастосунку (лише DML, без DDL)
--   freight_report  — аналітик: лише читання представлень
-- Паролі ролей задаються змінними середовища (див. config.env), тут — значення за замовчуванням.
-- =====================================================================
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'freight_app') THEN
        CREATE ROLE freight_app LOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'freight_report') THEN
        CREATE ROLE freight_report LOGIN;
    END IF;
END $$;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO freight_app, freight_report;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO freight_app;
GRANT INSERT, UPDATE, DELETE ON users, transport_requests, cargos, routes, request_equipment, assignments,
      vehicles, vehicle_types, vehicle_equipment, drivers, driver_licenses, driver_unavailability TO freight_app;
GRANT INSERT, UPDATE ON request_counters TO freight_app;              -- нумерація заявок
GRANT UPDATE (is_enabled) ON match_rules TO freight_app;              -- лише вмикати/вимикати правила
GRANT UPDATE (value) ON planning_params TO freight_app;               -- лише значення нормативів
GRANT INSERT ON status_history TO freight_app;                        -- журнал лише доповнюється
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO freight_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO freight_app;

GRANT SELECT ON v_requests_full, v_vehicles_full, v_drivers_full, v_completed_trips,
               v_vehicle_usage, v_monthly_stats, v_status_summary TO freight_report;
