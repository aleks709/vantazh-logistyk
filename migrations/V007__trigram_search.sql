-- run-as: superuser
-- =====================================================================
-- V007__trigram_search.sql — індексований пошук підрядка (ILIKE '%…%')
-- Звичайний B-tree не допомагає пошуку за входженням; GIN-індекс на триграмах
-- (pg_trgm) дозволяє знаходити «молоч» у «Молочна продукція» без повного перегляду таблиці.
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE INDEX ix_trgm_users_name       ON users     USING gin (full_name gin_trgm_ops);
CREATE INDEX ix_trgm_users_company    ON users     USING gin (company gin_trgm_ops);
CREATE INDEX ix_trgm_routes_origin    ON routes    USING gin (origin_address gin_trgm_ops);
CREATE INDEX ix_trgm_routes_dest      ON routes    USING gin (dest_address gin_trgm_ops);
CREATE INDEX ix_trgm_cargos_desc      ON cargos    USING gin (description gin_trgm_ops);
CREATE INDEX ix_trgm_vehicles_plate   ON vehicles  USING gin (plate_number gin_trgm_ops);
CREATE INDEX ix_trgm_vehicles_model   ON vehicles  USING gin (brand_model gin_trgm_ops);
CREATE INDEX ix_trgm_drivers_name     ON drivers   USING gin (full_name gin_trgm_ops);
CREATE INDEX ix_trgm_requests_number  ON transport_requests USING gin (request_number gin_trgm_ops);

GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO freight_app;   -- функції розширення
