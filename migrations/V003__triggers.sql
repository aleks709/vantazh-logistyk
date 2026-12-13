-- =====================================================================
-- V003__triggers.sql — тригери цілісності та автоматизації
-- =====================================================================

-- ---------------------------------------------------------------------
-- T1. Заявка: номер, початковий статус, updated_at, перевірка переходів
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_requests_before() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
DECLARE
    v_year SMALLINT;
    v_no   INT;
BEGIN
    IF TG_OP = 'INSERT' THEN
        -- маршрут має належати клієнту заявки
        IF NOT EXISTS (SELECT 1 FROM routes WHERE id = NEW.route_id AND client_id = NEW.client_id) THEN
            RAISE EXCEPTION 'Маршрут не належить клієнту заявки';
        END IF;
        NEW.status_id := COALESCE(NEW.status_id, status_id('NEW'));
        IF NEW.status_id <> status_id('NEW') THEN
            RAISE EXCEPTION 'Нова заявка повинна мати статус «Нова заявка»';
        END IF;
        -- нумерація без пропусків, окремо для кожного року; рядок лічильника блокується до кінця транзакції
        v_year := EXTRACT(YEAR FROM COALESCE(NEW.created_at, now()));
        INSERT INTO request_counters AS rc (year, last_value) VALUES (v_year, 1)
        ON CONFLICT (year) DO UPDATE SET last_value = rc.last_value + 1
        RETURNING last_value INTO v_no;
        NEW.request_number := 'ВП-' || v_year || '-' || lpad(v_no::text, 5, '0');
        RETURN NEW;
    END IF;

    NEW.updated_at := now();
    IF NEW.request_number IS DISTINCT FROM OLD.request_number THEN
        RAISE EXCEPTION 'Номер заявки змінювати заборонено';
    END IF;

    IF NEW.status_id IS DISTINCT FROM OLD.status_id THEN
        IF NOT EXISTS (SELECT 1 FROM status_transitions
                       WHERE from_status_id = OLD.status_id AND to_status_id = NEW.status_id) THEN
            RAISE EXCEPTION 'Недопустимий перехід статусу: «%» → «%»',
                (SELECT name FROM request_statuses WHERE id = OLD.status_id),
                (SELECT name FROM request_statuses WHERE id = NEW.status_id)
                USING ERRCODE = 'P0001';
        END IF;
        IF NEW.status_id = status_id('ASSIGNED')
           AND NOT EXISTS (SELECT 1 FROM assignments WHERE request_id = NEW.id AND is_active) THEN
            RAISE EXCEPTION 'Неможливо встановити статус «Призначено» без призначеного ТЗ і водія';
        END IF;
    ELSIF OLD.status_id NOT IN (status_id('NEW'), status_id('WAITING'))
          AND (NEW.pickup_at, NEW.deliver_by, NEW.route_id, NEW.client_id)
              IS DISTINCT FROM (OLD.pickup_at, OLD.deliver_by, OLD.route_id, OLD.client_id) THEN
        RAISE EXCEPTION 'Заявку в статусі «%» редагувати заборонено',
            (SELECT name FROM request_statuses WHERE id = OLD.status_id);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER requests_before
BEFORE INSERT OR UPDATE ON transport_requests
FOR EACH ROW EXECUTE FUNCTION trg_requests_before();

-- ---------------------------------------------------------------------
-- T2. Заявка: журнал статусів і побічні дії
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_requests_after() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
DECLARE
    v_comment VARCHAR := NULLIF(current_setting('app.status_comment', TRUE), '');
BEGIN
    IF TG_OP = 'INSERT' THEN
        INSERT INTO status_history (request_id, old_status_id, new_status_id, changed_by, changed_at, comment)
        VALUES (NEW.id, NULL, NEW.status_id, COALESCE(app_current_user(), NEW.created_by), NEW.created_at, 'Заявку створено');
        RETURN NEW;
    END IF;

    IF NEW.status_id IS DISTINCT FROM OLD.status_id THEN
        INSERT INTO status_history (request_id, old_status_id, new_status_id, changed_by, comment)
        VALUES (NEW.id, OLD.status_id, NEW.status_id, app_current_user(), v_comment);

        IF NEW.status_id = status_id('IN_TRANSIT') THEN
            UPDATE assignments SET actual_start = now() WHERE request_id = NEW.id AND is_active;
        ELSIF NEW.status_id = status_id('DONE') THEN
            UPDATE assignments SET actual_end = now() WHERE request_id = NEW.id AND is_active;
            -- пробіг = подача + маршрут
            UPDATE vehicles v SET mileage_km = v.mileage_km + (a.approach_km + rt.distance_km)::INT
              FROM assignments a, routes rt
             WHERE a.request_id = NEW.id AND a.is_active AND v.id = a.vehicle_id AND rt.id = NEW.route_id;
        ELSIF NEW.status_id IN (status_id('CANCELLED'), status_id('WAITING')) THEN
            UPDATE assignments
               SET is_active = FALSE,
                   cancel_reason = COALESCE(v_comment, 'Звільнено при зміні статусу заявки')
             WHERE request_id = NEW.id AND is_active;
        END IF;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER requests_after
AFTER INSERT OR UPDATE ON transport_requests
FOR EACH ROW EXECUTE FUNCTION trg_requests_after();

-- ---------------------------------------------------------------------
-- T3. Вантажі та обладнання заявки змінюються лише до призначення
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_request_items_guard() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
DECLARE
    v_req INT := CASE WHEN TG_OP = 'DELETE' THEN OLD.request_id ELSE NEW.request_id END;
BEGIN
    IF EXISTS (SELECT 1 FROM transport_requests WHERE id = v_req
               AND status_id NOT IN (status_id('NEW'), status_id('WAITING'))) THEN
        RAISE EXCEPTION 'Склад вантажу і вимоги до обладнання можна змінювати лише до призначення ресурсів';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$;

CREATE TRIGGER cargos_guard
BEFORE INSERT OR UPDATE OR DELETE ON cargos
FOR EACH ROW EXECUTE FUNCTION trg_request_items_guard();

CREATE TRIGGER request_equipment_guard
BEFORE INSERT OR UPDATE OR DELETE ON request_equipment
FOR EACH ROW EXECUTE FUNCTION trg_request_items_guard();

-- ---------------------------------------------------------------------
-- T4. Призначення: часове вікно і перевірка бізнес-правил на рівні БД
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_assignments_before_insert() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
DECLARE
    v_failed TEXT[];
    v_ev     RECORD;
BEGIN
    PERFORM 1 FROM transport_requests WHERE id = NEW.request_id AND status_id = status_id('WAITING') FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Призначати ресурси можна лише заявці у статусі «Очікує призначення»';
    END IF;

    SELECT m.failed_rules INTO v_failed FROM fn_match_vehicles(NEW.request_id) m WHERE m.vehicle_id = NEW.vehicle_id;
    IF v_failed IS NULL THEN
        RAISE EXCEPTION 'Транспортний засіб не знайдено або списано';
    ELSIF CARDINALITY(v_failed) > 0 THEN
        RAISE EXCEPTION 'ТЗ не відповідає вимогам заявки. Порушені правила: %',
            (SELECT string_agg(name, ', ' ORDER BY sort_order) FROM match_rules WHERE code = ANY (v_failed))
            USING ERRCODE = 'P0001';
    END IF;

    SELECT d.failed_rules INTO v_failed FROM fn_match_drivers(NEW.request_id, NEW.vehicle_id) d WHERE d.driver_id = NEW.driver_id;
    IF CARDINALITY(v_failed) > 0 THEN
        RAISE EXCEPTION 'Водій не може бути призначений. Причини: %',
            (SELECT string_agg(CASE f WHEN 'INACTIVE' THEN 'водій неактивний'
                                      WHEN 'LICENSE' THEN 'немає потрібної категорії посвідчення'
                                      WHEN 'LICENSE_EXPIRED' THEN 'посвідчення спливає до завершення рейсу'
                                      WHEN 'ADR_CERT' THEN 'немає чинного ADR-свідоцтва'
                                      WHEN 'UNAVAILABLE' THEN 'відпустка або лікарняний'
                                      WHEN 'BUSY' THEN 'зайнятий іншим рейсом'
                                      WHEN 'REST' THEN 'не забезпечено щоденний відпочинок між рейсами' END, ', ')
               FROM unnest(v_failed) AS f)
            USING ERRCODE = 'P0001';
    END IF;

    -- часове вікно і подачу завжди обчислює БД (значення від клієнта ігноруються)
    SELECT * INTO v_ev FROM fn_evaluate_rules(NEW.request_id, NEW.vehicle_id);
    NEW.approach_from_city_id := v_ev.from_city_id;
    NEW.approach_km           := v_ev.approach_km;
    NEW.planned_start         := v_ev.planned_start;
    NEW.planned_end           := v_ev.planned_end;
    NEW.is_active             := TRUE;
    RETURN NEW;
END;
$$;

CREATE TRIGGER assignments_before_insert
BEFORE INSERT ON assignments
FOR EACH ROW EXECUTE FUNCTION trg_assignments_before_insert();

CREATE OR REPLACE FUNCTION trg_assignments_after() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
DECLARE
    v_prev TEXT := current_setting('app.user_id', TRUE);
BEGIN
    IF TG_OP = 'INSERT' THEN
        PERFORM set_config('app.status_comment',
                'Призначено ТЗ ' || (SELECT plate_number FROM vehicles WHERE id = NEW.vehicle_id)
                || ', водій ' || (SELECT full_name FROM drivers WHERE id = NEW.driver_id)
                || ', подача ' || NEW.approach_km || ' км', TRUE);
        PERFORM set_config('app.user_id', NEW.assigned_by::text, TRUE);
        UPDATE transport_requests SET status_id = status_id('ASSIGNED') WHERE id = NEW.request_id;
        PERFORM set_config('app.status_comment', '', TRUE);
        PERFORM set_config('app.user_id', COALESCE(v_prev, ''), TRUE);
    ELSIF OLD.is_active AND NOT NEW.is_active THEN
        PERFORM set_config('app.status_comment', 'Призначення скасовано: ' || NEW.cancel_reason, TRUE);
        UPDATE transport_requests SET status_id = status_id('WAITING')
         WHERE id = NEW.request_id AND status_id = status_id('ASSIGNED');
        PERFORM set_config('app.status_comment', '', TRUE);
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER assignments_after
AFTER INSERT OR UPDATE OF is_active ON assignments
FOR EACH ROW EXECUTE FUNCTION trg_assignments_after();

CREATE OR REPLACE FUNCTION trg_assignments_guard() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
BEGIN
    IF (NEW.request_id, NEW.vehicle_id, NEW.driver_id, NEW.planned_start, NEW.planned_end)
       IS DISTINCT FROM (OLD.request_id, OLD.vehicle_id, OLD.driver_id, OLD.planned_start, OLD.planned_end) THEN
        RAISE EXCEPTION 'Змінювати ТЗ, водія або планове вікно призначення заборонено — скасуйте його і створіть нове';
    END IF;
    IF NOT OLD.is_active AND NEW.is_active THEN
        RAISE EXCEPTION 'Скасоване призначення не можна відновити';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER assignments_guard
BEFORE UPDATE ON assignments
FOR EACH ROW EXECUTE FUNCTION trg_assignments_guard();

-- ---------------------------------------------------------------------
-- T5. ТЗ з незавершеними рейсами не можна відправити на ремонт чи списати
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_vehicles_status_guard() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
BEGIN
    IF NEW.status <> 'active' AND OLD.status = 'active' AND EXISTS (
        SELECT 1 FROM assignments a JOIN transport_requests r ON r.id = a.request_id
        WHERE a.vehicle_id = NEW.id AND a.is_active
          AND r.status_id IN (status_id('ASSIGNED'), status_id('IN_TRANSIT'))) THEN
        RAISE EXCEPTION 'ТЗ % має незавершені призначення — спочатку перепризначте заявки', NEW.plate_number;
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER vehicles_status_guard
BEFORE UPDATE OF status ON vehicles
FOR EACH ROW EXECUTE FUNCTION trg_vehicles_status_guard();

-- ---------------------------------------------------------------------
-- T6. Маршрут, що вже використовується в заявках після призначення, змінювати не можна
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION trg_routes_guard() RETURNS TRIGGER LANGUAGE plpgsql AS
$$
BEGIN
    IF EXISTS (SELECT 1 FROM transport_requests WHERE route_id = OLD.id
               AND status_id NOT IN (status_id('NEW'), status_id('WAITING'))) THEN
        RAISE EXCEPTION 'Маршрут використовується в заявках, що вже виконуються або виконані — створіть новий маршрут';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER routes_guard
BEFORE UPDATE ON routes
FOR EACH ROW EXECUTE FUNCTION trg_routes_guard();
