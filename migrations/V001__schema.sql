-- =====================================================================
-- V001__schema.sql — схема бази даних «Управління вантажними перевезеннями»
-- СУБД: PostgreSQL 14+. Розширення btree_gist потрібне для EXCLUDE-обмежень.
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- ---------------------------------------------------------------------
-- 1. Довідники
-- ---------------------------------------------------------------------
CREATE TABLE roles (
    id    SMALLSERIAL PRIMARY KEY,
    code  VARCHAR(20) NOT NULL UNIQUE,
    name  VARCHAR(60) NOT NULL
);
COMMENT ON TABLE roles IS 'Ролі користувачів системи';

CREATE TABLE request_statuses (
    id          SMALLSERIAL PRIMARY KEY,
    code        VARCHAR(20) NOT NULL UNIQUE,
    name        VARCHAR(40) NOT NULL UNIQUE,
    sort_order  SMALLINT    NOT NULL,
    is_final    BOOLEAN     NOT NULL DEFAULT FALSE
);

CREATE TABLE status_transitions (
    from_status_id  SMALLINT NOT NULL REFERENCES request_statuses(id),
    to_status_id    SMALLINT NOT NULL REFERENCES request_statuses(id),
    PRIMARY KEY (from_status_id, to_status_id),
    CHECK (from_status_id <> to_status_id)
);
COMMENT ON TABLE status_transitions IS 'Граф дозволених переходів статусів (кінцевий автомат)';

CREATE TABLE cities (
    id      SERIAL PRIMARY KEY,
    name    VARCHAR(60)  NOT NULL,
    region  VARCHAR(60)  NOT NULL,
    lat     NUMERIC(8,5) NOT NULL CHECK (lat BETWEEN -90 AND 90),
    lon     NUMERIC(8,5) NOT NULL CHECK (lon BETWEEN -180 AND 180),
    UNIQUE (name, region)
);

-- Відстані автошляхами між містами (симетрична матриця: зберігається пара city_a < city_b)
CREATE TABLE city_distances (
    city_a  INT NOT NULL REFERENCES cities(id),
    city_b  INT NOT NULL REFERENCES cities(id),
    km      NUMERIC(7,1) NOT NULL CHECK (km > 0),
    is_estimated BOOLEAN NOT NULL DEFAULT FALSE,   -- TRUE: оцінено за координатами
    PRIMARY KEY (city_a, city_b),
    CHECK (city_a < city_b)
);

CREATE TABLE license_categories (
    code        VARCHAR(4)   PRIMARY KEY,
    description VARCHAR(120) NOT NULL
);

CREATE TABLE body_types (
    id    SMALLSERIAL PRIMARY KEY,
    code  VARCHAR(20) NOT NULL UNIQUE,
    name  VARCHAR(60) NOT NULL UNIQUE
);

CREATE TABLE cargo_types (
    id                     SMALLSERIAL PRIMARY KEY,
    code                   VARCHAR(20) NOT NULL UNIQUE,
    name                   VARCHAR(80) NOT NULL UNIQUE,
    requires_temp_control  BOOLEAN NOT NULL DEFAULT FALSE,
    is_hazardous           BOOLEAN NOT NULL DEFAULT FALSE,
    description            TEXT
);

CREATE TABLE body_cargo_compatibility (
    body_type_id   SMALLINT NOT NULL REFERENCES body_types(id)  ON DELETE CASCADE,
    cargo_type_id  SMALLINT NOT NULL REFERENCES cargo_types(id) ON DELETE CASCADE,
    PRIMARY KEY (body_type_id, cargo_type_id)
);

-- Додаткове обладнання ТЗ (гідроборт, маніпулятор…) — структуровані «спеціальні умови»
CREATE TABLE equipment (
    id           SMALLSERIAL PRIMARY KEY,
    code         VARCHAR(20)  NOT NULL UNIQUE,
    name         VARCHAR(80)  NOT NULL UNIQUE,
    description  VARCHAR(200) NOT NULL
);
COMMENT ON TABLE equipment IS 'Довідник обладнання / можливостей ТЗ, яких може вимагати заявка';

-- Бізнес-правила підбору (зміст правил — у fn_evaluate_rules, керування — тут)
CREATE TABLE match_rules (
    code        VARCHAR(20) PRIMARY KEY,
    name        VARCHAR(80) NOT NULL,
    description TEXT        NOT NULL,
    level       VARCHAR(10) NOT NULL CHECK (level IN ('type','vehicle')),
    is_enabled  BOOLEAN     NOT NULL DEFAULT TRUE,
    sort_order  SMALLINT    NOT NULL
);

-- Параметри планування (нормативи), які використовують правила
CREATE TABLE planning_params (
    code        VARCHAR(30)   PRIMARY KEY,
    value       NUMERIC(10,3) NOT NULL,
    unit        VARCHAR(20)   NOT NULL,
    description VARCHAR(200)  NOT NULL,
    min_value   NUMERIC(10,3) NOT NULL,
    max_value   NUMERIC(10,3) NOT NULL,
    CHECK (value BETWEEN min_value AND max_value)
);
COMMENT ON TABLE planning_params IS 'Нормативи: тривалість завантаження, режим праці водіїв (ЄС 561/2006), коефіцієнт заповнення підлоги';

-- ---------------------------------------------------------------------
-- 2. Користувачі
-- ---------------------------------------------------------------------
CREATE TABLE users (
    id             SERIAL PRIMARY KEY,
    email          VARCHAR(120) NOT NULL,
    password_hash  VARCHAR(255) NOT NULL,
    full_name      VARCHAR(120) NOT NULL,
    phone          VARCHAR(20),
    company        VARCHAR(120),
    role_id        SMALLINT     NOT NULL REFERENCES roles(id),
    is_active      BOOLEAN      NOT NULL DEFAULT TRUE,
    created_at     TIMESTAMPTZ  NOT NULL DEFAULT now(),
    last_login_at  TIMESTAMPTZ,
    CONSTRAINT chk_users_email CHECK (email ~* '^[^@\s]+@[^@\s]+\.[^@\s]+$'),
    CONSTRAINT chk_users_phone CHECK (phone IS NULL OR phone ~ '^\+380 \d{2} \d{3} \d{2} \d{2}$')
);
CREATE UNIQUE INDEX users_email_key ON users (lower(email));   -- e-mail унікальний без урахування регістру

-- ---------------------------------------------------------------------
-- 3. Транспорт
-- ---------------------------------------------------------------------
CREATE TABLE vehicle_types (
    id                SERIAL PRIMARY KEY,
    name              VARCHAR(100) NOT NULL UNIQUE,
    body_type_id      SMALLINT     NOT NULL REFERENCES body_types(id),
    required_license  VARCHAR(4)   NOT NULL REFERENCES license_categories(code),
    max_weight_kg     NUMERIC(8,1) NOT NULL CHECK (max_weight_kg > 0),
    max_volume_m3     NUMERIC(6,2) NOT NULL CHECK (max_volume_m3 > 0),
    inner_length_m    NUMERIC(5,2) NOT NULL CHECK (inner_length_m > 0),
    inner_width_m     NUMERIC(5,2) NOT NULL CHECK (inner_width_m  > 0),
    inner_height_m    NUMERIC(5,2) NOT NULL CHECK (inner_height_m > 0),
    is_refrigerated   BOOLEAN      NOT NULL DEFAULT FALSE,
    temp_min_c        NUMERIC(4,1),
    temp_max_c        NUMERIC(4,1),
    adr_allowed       BOOLEAN      NOT NULL DEFAULT FALSE,
    avg_speed_kmh     NUMERIC(4,1) NOT NULL DEFAULT 65 CHECK (avg_speed_kmh BETWEEN 20 AND 110),
    cost_per_km       NUMERIC(7,2) NOT NULL CHECK (cost_per_km > 0),
    CONSTRAINT chk_vt_temp CHECK (
        (is_refrigerated AND temp_min_c IS NOT NULL AND temp_max_c IS NOT NULL AND temp_min_c <= temp_max_c)
        OR (NOT is_refrigerated AND temp_min_c IS NULL AND temp_max_c IS NULL))
);

CREATE TABLE vehicles (
    id               SERIAL PRIMARY KEY,
    plate_number     VARCHAR(8)   NOT NULL UNIQUE,
    vehicle_type_id  INT          NOT NULL REFERENCES vehicle_types(id),
    brand_model      VARCHAR(80)  NOT NULL,
    manufacture_year SMALLINT     NOT NULL,
    vin              CHAR(17)     UNIQUE,
    base_city_id     INT          NOT NULL REFERENCES cities(id),   -- місто базування (стоянка)
    mileage_km       INT          NOT NULL DEFAULT 0 CHECK (mileage_km >= 0),
    status           VARCHAR(15)  NOT NULL DEFAULT 'active',
    notes            TEXT,
    CONSTRAINT chk_vehicle_status CHECK (status IN ('active','maintenance','decommissioned')),
    CONSTRAINT chk_vehicle_year   CHECK (manufacture_year BETWEEN 1990 AND 2100),
    -- український номерний знак: 2 літери коду регіону, 4 цифри, 2 літери серії (кирилиця, що збігається з латиницею)
    CONSTRAINT chk_vehicle_plate  CHECK (plate_number ~ '^[АВЕІКМНОРСТХ]{2}[0-9]{4}[АВЕІКМНОРСТХ]{2}$'),
    CONSTRAINT chk_vehicle_vin    CHECK (vin IS NULL OR vin ~ '^[A-HJ-NPR-Z0-9]{17}$')
);

CREATE TABLE vehicle_equipment (
    vehicle_id    INT      NOT NULL REFERENCES vehicles(id)  ON DELETE CASCADE,
    equipment_id  SMALLINT NOT NULL REFERENCES equipment(id),
    PRIMARY KEY (vehicle_id, equipment_id)
);

-- ---------------------------------------------------------------------
-- 4. Водії
-- ---------------------------------------------------------------------
CREATE TABLE drivers (
    id                     SERIAL PRIMARY KEY,
    full_name              VARCHAR(120) NOT NULL,
    phone                  VARCHAR(20)  NOT NULL UNIQUE,
    license_number         VARCHAR(9)   NOT NULL UNIQUE,
    license_valid_until    DATE         NOT NULL,
    adr_certificate_until  DATE,
    experience_years       SMALLINT     NOT NULL DEFAULT 0 CHECK (experience_years BETWEEN 0 AND 60),
    hired_at               DATE         NOT NULL DEFAULT CURRENT_DATE,
    is_active              BOOLEAN      NOT NULL DEFAULT TRUE,
    user_id                INT          UNIQUE REFERENCES users(id) ON DELETE SET NULL,
    CONSTRAINT chk_driver_phone   CHECK (phone ~ '^\+380 \d{2} \d{3} \d{2} \d{2}$'),
    CONSTRAINT chk_driver_license CHECK (license_number ~ '^[А-ЯІЇЄ]{3}\d{6}$')
);

CREATE TABLE driver_licenses (
    driver_id      INT        NOT NULL REFERENCES drivers(id) ON DELETE CASCADE,
    category_code  VARCHAR(4) NOT NULL REFERENCES license_categories(code),
    PRIMARY KEY (driver_id, category_code)
);

CREATE TABLE driver_unavailability (
    id         SERIAL PRIMARY KEY,
    driver_id  INT  NOT NULL REFERENCES drivers(id) ON DELETE CASCADE,
    date_from  DATE NOT NULL,
    date_to    DATE NOT NULL,
    reason     VARCHAR(100) NOT NULL,
    CHECK (date_from <= date_to),
    CONSTRAINT excl_driver_absence EXCLUDE USING gist (driver_id WITH =, daterange(date_from, date_to, '[]') WITH &&)
);

-- ---------------------------------------------------------------------
-- 5. Маршрути (повторно використовувані), заявки, вантажі
-- ---------------------------------------------------------------------
CREATE TABLE routes (
    id              SERIAL PRIMARY KEY,
    client_id       INT          NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    origin_city_id  INT          NOT NULL REFERENCES cities(id),
    origin_address  VARCHAR(200) NOT NULL,
    dest_city_id    INT          NOT NULL REFERENCES cities(id),
    dest_address    VARCHAR(200) NOT NULL,
    distance_km     NUMERIC(7,1) NOT NULL CHECK (distance_km > 0),
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT uq_route UNIQUE (client_id, origin_city_id, origin_address, dest_city_id, dest_address),
    CHECK (origin_city_id <> dest_city_id OR origin_address <> dest_address)
);
COMMENT ON TABLE routes IS 'Маршрути клієнтів: один маршрут використовується багатьма заявками (типові рейси)';

-- Лічильник номерів заявок окремо для кожного року (номери без пропусків, з 1 щороку)
CREATE TABLE request_counters (
    year        SMALLINT PRIMARY KEY,
    last_value  INT NOT NULL CHECK (last_value > 0)
);

CREATE TABLE transport_requests (
    id                 SERIAL PRIMARY KEY,
    request_number     VARCHAR(20) NOT NULL UNIQUE,          -- формує тригер: ВП-2026-00001
    client_id          INT         NOT NULL REFERENCES users(id),
    route_id           INT         NOT NULL REFERENCES routes(id),
    pickup_at          TIMESTAMPTZ NOT NULL,                 -- час подачі під завантаження
    deliver_by         TIMESTAMPTZ NOT NULL,                 -- крайній термін доставки
    status_id          SMALLINT    NOT NULL REFERENCES request_statuses(id),
    special_conditions TEXT,
    created_by         INT         NOT NULL REFERENCES users(id),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT chk_req_dates CHECK (deliver_by > pickup_at)
);

CREATE TABLE request_equipment (
    request_id    INT      NOT NULL REFERENCES transport_requests(id) ON DELETE CASCADE,
    equipment_id  SMALLINT NOT NULL REFERENCES equipment(id),
    PRIMARY KEY (request_id, equipment_id)
);
COMMENT ON TABLE request_equipment IS 'Обладнання, якого вимагає заявка (структуровані спеціальні умови)';

CREATE TABLE cargos (
    id                SERIAL PRIMARY KEY,
    request_id        INT          NOT NULL REFERENCES transport_requests(id) ON DELETE CASCADE,
    cargo_type_id     SMALLINT     NOT NULL REFERENCES cargo_types(id),
    description       VARCHAR(200) NOT NULL,
    quantity          INT          NOT NULL DEFAULT 1 CHECK (quantity BETWEEN 1 AND 10000),
    unit_weight_kg    NUMERIC(8,1) NOT NULL CHECK (unit_weight_kg > 0),
    length_m          NUMERIC(5,2) NOT NULL CHECK (length_m > 0),
    width_m           NUMERIC(5,2) NOT NULL CHECK (width_m  > 0),
    height_m          NUMERIC(5,2) NOT NULL CHECK (height_m > 0),
    total_weight_kg   NUMERIC(10,1) GENERATED ALWAYS AS (unit_weight_kg * quantity) STORED,
    total_volume_m3   NUMERIC(10,3) GENERATED ALWAYS AS (length_m * width_m * height_m * quantity) STORED,
    is_stackable      BOOLEAN  NOT NULL DEFAULT TRUE,
    max_stack_layers  SMALLINT NOT NULL DEFAULT 2 CHECK (max_stack_layers BETWEEN 1 AND 6),
    is_fragile        BOOLEAN  NOT NULL DEFAULT FALSE,
    temp_min_c        NUMERIC(4,1),
    temp_max_c        NUMERIC(4,1),
    adr_class         VARCHAR(4),
    CONSTRAINT chk_cargo_temp CHECK (
        (temp_min_c IS NULL AND temp_max_c IS NULL)
        OR (temp_min_c IS NOT NULL AND temp_max_c IS NOT NULL AND temp_min_c <= temp_max_c)),
    CONSTRAINT chk_cargo_adr CHECK (adr_class IS NULL OR adr_class IN ('1','2','3','4.1','4.2','4.3','5.1','5.2','6.1','6.2','7','8','9')),
    -- крихкий вантаж не штабелюється
    CONSTRAINT chk_cargo_fragile CHECK (NOT is_fragile OR NOT is_stackable)
);

-- ---------------------------------------------------------------------
-- 6. Призначення та історія
-- ---------------------------------------------------------------------
CREATE TABLE assignments (
    id              SERIAL PRIMARY KEY,
    request_id      INT         NOT NULL REFERENCES transport_requests(id) ON DELETE CASCADE,
    vehicle_id      INT         NOT NULL REFERENCES vehicles(id),
    driver_id       INT         NOT NULL REFERENCES drivers(id),
    assigned_by     INT         NOT NULL REFERENCES users(id),
    assigned_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    approach_from_city_id INT   NOT NULL REFERENCES cities(id),   -- звідки ТЗ їде на подачу
    approach_km     NUMERIC(7,1) NOT NULL CHECK (approach_km >= 0),
    planned_start   TIMESTAMPTZ NOT NULL,                         -- виїзд на подачу
    planned_end     TIMESTAMPTZ NOT NULL,                         -- завершення розвантаження
    actual_start    TIMESTAMPTZ,
    actual_end      TIMESTAMPTZ,
    is_active       BOOLEAN     NOT NULL DEFAULT TRUE,
    cancel_reason   VARCHAR(200),
    CHECK (planned_end > planned_start),
    CHECK (actual_end IS NULL OR (actual_start IS NOT NULL AND actual_end >= actual_start)),
    CHECK (is_active OR cancel_reason IS NOT NULL),
    CONSTRAINT excl_vehicle_busy EXCLUDE USING gist
        (vehicle_id WITH =, tstzrange(planned_start, planned_end, '[)') WITH &&) WHERE (is_active),
    CONSTRAINT excl_driver_busy EXCLUDE USING gist
        (driver_id  WITH =, tstzrange(planned_start, planned_end, '[)') WITH &&) WHERE (is_active)
);
CREATE UNIQUE INDEX ux_assignments_active_request ON assignments(request_id) WHERE is_active;

CREATE TABLE status_history (
    id             BIGSERIAL PRIMARY KEY,
    request_id     INT         NOT NULL REFERENCES transport_requests(id) ON DELETE CASCADE,
    old_status_id  SMALLINT    REFERENCES request_statuses(id),
    new_status_id  SMALLINT    NOT NULL REFERENCES request_statuses(id),
    changed_by     INT         REFERENCES users(id),
    changed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    comment        VARCHAR(250)
);

-- ---------------------------------------------------------------------
-- 7. Індекси
-- ---------------------------------------------------------------------
CREATE INDEX ix_requests_status_pickup ON transport_requests(status_id, pickup_at DESC);
CREATE INDEX ix_requests_client        ON transport_requests(client_id, created_at DESC);
CREATE INDEX ix_requests_pickup        ON transport_requests(pickup_at);
CREATE INDEX ix_requests_route         ON transport_requests(route_id);
CREATE INDEX ix_cargos_request         ON cargos(request_id);
CREATE INDEX ix_cargos_type            ON cargos(cargo_type_id);
CREATE INDEX ix_vehicles_type          ON vehicles(vehicle_type_id);
CREATE INDEX ix_vehicles_status        ON vehicles(status);
CREATE INDEX ix_vehicle_equipment_eq   ON vehicle_equipment(equipment_id);
CREATE INDEX ix_assign_vehicle_end     ON assignments(vehicle_id, planned_end DESC) WHERE is_active;  -- поточне місцеперебування ТЗ
CREATE INDEX ix_assign_driver          ON assignments(driver_id);
CREATE INDEX ix_history_request        ON status_history(request_id, changed_at);
CREATE INDEX ix_routes_cities          ON routes(origin_city_id, dest_city_id);
