"""
seed.py — реалістичні тестові дані: компанії-клієнти з типовими маршрутами, автопарк з
регіональними номерами, водії з різними категоріями, ~150 заявок за 4 місяці.
Заявки обробляються в хронологічному порядку через функції та тригери БД
(fn_change_status, fn_auto_assign), тож історія статусів, подача і пробіг — справжні.
Генератор детермінований (фіксоване зерно), дати відраховуються від поточного дня.
"""
import random
import string
from datetime import datetime, timedelta, timezone, time as dtime
import psycopg2
from werkzeug.security import generate_password_hash

R = random.Random(2026)
KYIV = timezone(timedelta(hours=2))
NOW = datetime.now(KYIV).replace(minute=0, second=0, microsecond=0)

PLATE_LETTERS = "АВЕІКМНОРСТХ"
REGION = {  # код області на номерному знаку
    "Київ": ["АА", "КА"], "Біла Церква": ["АІ", "КІ"], "Львів": ["ВС", "НС"], "Одеса": ["ВН", "НН"],
    "Дніпро": ["АЕ", "КЕ"], "Харків": ["АХ", "КХ"], "Вінниця": ["АВ"], "Житомир": ["АМ"], "Полтава": ["ВІ"],
    "Рівне": ["ВК"], "Тернопіль": ["ВО"], "Чернігів": ["СВ"], "Запоріжжя": ["АР"], "Хмельницький": ["ВХ"],
    "Ужгород": ["АО"], "Черкаси": ["СА"], "Суми": ["ВМ"], "Кропивницький": ["ВА"], "Миколаїв": ["ВЕ"],
    "Луцьк": ["АС"], "Івано-Франківськ": ["АТ"], "Чернівці": ["СЕ"],
}
OPERATORS = ["67", "68", "96", "97", "98", "50", "66", "95", "99", "63", "73", "93"]
MALE = ["Олександр", "Андрій", "Сергій", "Віталій", "Дмитро", "Іван", "Микола", "Василь", "Юрій", "Олег",
        "Роман", "Тарас", "Богдан", "Максим", "Артем", "Петро", "Володимир", "Ігор", "Михайло", "Степан",
        "Денис", "Віктор", "Євген", "Ярослав", "Анатолій", "Руслан", "Валерій", "Костянтин", "Назар", "Павло"]
FEMALE = ["Олена", "Ірина", "Наталія", "Світлана", "Тетяна", "Оксана", "Юлія", "Марія", "Ганна", "Людмила", "Вікторія", "Катерина"]
FATHERS = [("Олександрович", "Олександрівна"), ("Андрійович", "Андріївна"), ("Сергійович", "Сергіївна"),
           ("Іванович", "Іванівна"), ("Миколайович", "Миколаївна"), ("Васильович", "Василівна"),
           ("Петрович", "Петрівна"), ("Михайлович", "Михайлівна"), ("Володимирович", "Володимирівна"),
           ("Ігорович", "Ігорівна"), ("Степанович", "Степанівна"), ("Вікторович", "Вікторівна"),
           ("Анатолійович", "Анатоліївна"), ("Богданович", "Богданівна"), ("Юрійович", "Юріївна"),
           ("Олегович", "Олегівна"), ("Романович", "Романівна"), ("Ярославович", "Ярославівна"),
           ("Григорович", "Григорівна"), ("Леонідович", "Леонідівна")]
SURNAMES = ["Шевченко", "Коваленко", "Бондаренко", "Ткаченко", "Кравченко", "Олійник", "Шевчук", "Поліщук",
            "Лисенко", "Мельник", "Савченко", "Руденко", "Мороз", "Марченко", "Гнатюк", "Кравчук", "Бойко",
            "Ковальчук", "Павленко", "Яковенко", "Онищенко", "Демченко", "Захарченко", "Литвин", "Гуменюк",
            "Козак", "Пономаренко", "Сидоренко", "Головко", "Дячук", "Федорук", "Остапчук", "Гаврилюк",
            "Микитюк", "Семенюк", "Стасюк", "Волошин", "Білоус", "Карпенко", "Лук’яненко", "Вовк", "Петрук",
            "Кушнір", "Слюсар", "Гордієнко", "Романюк", "Тарасенко", "Нестеренко", "Приходько"]
STREETS = ["вул. Промислова", "вул. Складська", "вул. Заводська", "вул. Індустріальна", "вул. Логістична",
           "вул. Транспортна", "вул. Київська", "вул. Шевченка", "вул. Соборна", "вул. Незалежності",
           "просп. Перемоги", "вул. Залізнична", "вул. Елеваторна", "вул. Кільцева", "вул. Польова",
           "вул. Енергетиків", "вул. Будівельників", "вул. Хліборобна", "вул. Садова", "вул. Митна"]


def phone(used):
    while True:
        p = f"+380 {R.choice(OPERATORS)} {R.randint(100, 999)} {R.randint(10, 99)} {R.randint(10, 99)}"
        if p not in used:
            used.add(p)
            return p


def person(female=False, used=None):
    if female:   # жіночі форми однакові для прізвищ на -ко, -ук, -юк
        s = R.choice([x for x in SURNAMES if x.endswith(("ко", "ук", "юк"))])
        return f"{s} {R.choice(FEMALE)} {R.choice(FATHERS)[1]}"
    s = R.choice(SURNAMES)
    return f"{s} {R.choice(MALE)} {R.choice(FATHERS)[0]}"


def address():
    return f"{R.choice(STREETS)}, {R.randint(1, 180)}"


def run(conn):
    cur = conn.cursor()

    def one(q, p=None):
        cur.execute(q, p)
        return cur.fetchone()[0]

    cur.execute("SELECT name, id FROM cities"); city = dict(cur.fetchall())
    cur.execute("SELECT code, id FROM cargo_types"); ctype = dict(cur.fetchall())
    cur.execute("SELECT code, id FROM equipment"); eq = dict(cur.fetchall())
    cur.execute("SELECT city_a, city_b, km FROM city_distances")
    dist = {}
    for a, b, km in cur.fetchall():
        dist[(a, b)] = dist[(b, a)] = float(km)
    used_phones = set()

    # ---------------- персонал ----------------
    pw = generate_password_hash("demo123")
    uid = {}

    def add_user(email, name, role, company=None, created_days=150):
        uid[email] = one("""INSERT INTO users (email, password_hash, full_name, phone, company, role_id, created_at)
                            VALUES (%s,%s,%s,%s,%s,(SELECT id FROM roles WHERE code=%s), %s) RETURNING id""",
                         (email, pw, name, phone(used_phones), company, role, NOW - timedelta(days=created_days)))
    add_user("admin@freight.ua", "Литвиненко Олександр Петрович", "admin")
    add_user("dispatcher@freight.ua", "Мельник Ірина Петрівна", "dispatcher")
    add_user("dispatcher2@freight.ua", "Гончаренко Андрій Васильович", "dispatcher")
    add_user("dispatcher3@freight.ua", "Кузьменко Світлана Олегівна", "dispatcher")
    dispatchers = [uid["dispatcher@freight.ua"], uid["dispatcher2@freight.ua"], uid["dispatcher3@freight.ua"]]

    # ---------------- клієнти: (email, контакт, жінка?, компанія, базове місто, профілі вантажу, частота) ----------------
    clients = [
        ("client@freight.ua", "Шевчук Олена Миколаївна", "ТОВ «Молочний край»", "Біла Церква", ["milk", "yogurt", "cheese"], 4),
        ("logistics@agro-pivden.ua", "Ткаченко Василь Іванович", "ТОВ «Агро-Південь»", "Миколаїв", ["veg", "oil", "harv", "seed"], 3),
        ("supply@budmontazh.ua", "Кравчук Дмитро Олегович", "ТОВ «БудМонтаж»", "Київ", ["brick", "rebar", "jcb", "drywall"], 3),
        ("orders@pharmalux.ua", "Литвин Наталія Сергіївна", "ПрАТ «ФармаЛюкс»", "Київ", ["pharma", "pharma_room"], 3),
        ("delivery@technomarket.ua", "Савченко Роман Юрійович", "ТОВ «ТехноМаркет»", "Дніпро", ["fridge", "tv", "furn"], 3),
        ("tender@himpostach.ua", "Бондар Сергій Анатолійович", "ТОВ «ХімПостач»", "Запоріжжя", ["paint", "gas", "diesel"], 2),
        ("sklad@freshmeat.ua", "Гордієнко Тетяна Василівна", "ТОВ «Фреш Міт»", "Вінниця", ["frozen", "chilled_meat"], 3),
        ("buh@mebli-karpaty.ua", "Федорук Ярослав Михайлович", "ТОВ «Меблі Карпат»", "Івано-Франківськ", ["furn", "kitchen"], 2),
        ("logist@zernoprom.ua", "Нестеренко Ігор Петрович", "ПП «ЗерноПром»", "Полтава", ["seed", "bags"], 2),
        ("office@kyivbeton.ua", "Остапчук Ганна Олегівна", "ТОВ «КиївБетон»", "Київ", ["cement", "brick"], 2),
        ("shop@ecomarket.ua", "Кушнір Оксана Ігорівна", "ТОВ «ЕкоМаркет»", "Львів", ["veg", "general", "milk"], 3),
        ("service@agrotech-service.ua", "Петрук Михайло Степанович", "ТОВ «АгроТех Сервіс»", "Кропивницький", ["harv", "parts", "tractor"], 2),
    ]
    client_info = {}
    for i, (email, name, company, base, prof, freq) in enumerate(clients):
        add_user(email, name, "client", company, created_days=140 - i * 3)
        client_info[email] = (base, prof, freq)

    # ---------------- типи ТЗ ----------------
    vtypes = [
        # назва, кузов, кат., кг, м3, Д, Ш, В, реф, tmin, tmax, adr, км/год, грн/км
        ("Фургон малотоннажний 1,5 т", "VAN", "B", 1500, 13, 3.40, 1.85, 1.95, False, None, None, False, 75, 19),
        ("Фургон середньотоннажний 5 т", "VAN", "C1", 5000, 36, 6.20, 2.40, 2.40, False, None, None, True, 70, 27),
        ("Тентований 10 т", "TENT", "C", 10000, 50, 7.20, 2.45, 2.60, False, None, None, False, 68, 33),
        ("Тент-напівпричіп 20 т (євро-фура)", "TENT", "CE", 22000, 86, 13.60, 2.45, 2.70, False, None, None, True, 65, 43),
        ("Мега-трейлер 20 т", "TENT", "CE", 22000, 100, 13.60, 2.48, 3.00, False, None, None, False, 65, 45),
        ("Рефрижератор 3 т", "REFR", "C1", 3000, 18, 4.20, 2.10, 2.00, True, -20, 12, False, 70, 25),
        ("Рефрижератор-напівпричіп 20 т", "REFR", "CE", 21000, 82, 13.40, 2.46, 2.60, True, -25, 25, False, 65, 49),
        ("Ізотермічний фургон 5 т", "ISOTHERM", "C1", 5000, 30, 6.00, 2.30, 2.20, False, None, None, False, 70, 26),
        ("Бортова платформа 10 т", "FLATBED", "C", 10000, 55, 7.50, 2.45, 3.00, False, None, None, False, 65, 31),
        ("Низькорамний трал 40 т", "LOWBED", "CE", 40000, 126, 12.00, 3.00, 3.50, False, None, None, False, 50, 62),
        ("Автоцистерна 20 м³", "TANK", "CE", 18000, 20, 8.00, 2.40, 2.00, False, None, None, True, 60, 46),
        ("Контейнеровоз 40 футів", "CONTAINER", "CE", 26000, 67, 12.00, 2.35, 2.39, False, None, None, True, 65, 44),
    ]
    vt = {}
    for t in vtypes:
        vt[t[0]] = (one("""INSERT INTO vehicle_types (name, body_type_id, required_license, max_weight_kg, max_volume_m3,
                              inner_length_m, inner_width_m, inner_height_m, is_refrigerated, temp_min_c, temp_max_c,
                              adr_allowed, avg_speed_kmh, cost_per_km)
                          VALUES (%s,(SELECT id FROM body_types WHERE code=%s),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", t),
                    t[1], t[2])

    fleet = [  # тип, моделі, к-сть, бази, обладнання {код: ймовірність}
        ("Фургон малотоннажний 1,5 т", ["Renault Master", "Mercedes-Benz Sprinter 316 CDI", "Ford Transit 350", "Peugeot Boxer", "Fiat Ducato"], 6,
         ["Київ", "Львів", "Дніпро", "Одеса"], {"TAIL_LIFT": .3, "GPS": .9, "PALLET_JACK": .5}),
        ("Фургон середньотоннажний 5 т", ["MAN TGL 8.190", "Iveco Eurocargo 75E", "Mercedes-Benz Atego 816", "Isuzu NQR 90"], 4,
         ["Київ", "Харків", "Львів"], {"TAIL_LIFT": .6, "GPS": .9, "PALLET_JACK": .6, "SIDE_LOAD": .2}),
        ("Тентований 10 т", ["MAN TGM 18.290", "DAF LF 290", "Iveco Eurocargo 180E", "Volvo FL 280"], 4,
         ["Київ", "Дніпро", "Вінниця"], {"SIDE_LOAD": .6, "STRAPS": .9, "GPS": .8, "TAIL_LIFT": .2}),
        ("Тент-напівпричіп 20 т (євро-фура)", ["DAF XF 480 + Schmitz S.CS", "Volvo FH 460 + Krone Profi Liner", "Scania R450 + Kögel Cargo",
          "Mercedes-Benz Actros 1845 + Wielton", "MAN TGX 18.470 + Schwarzmüller", "Renault T 480 + Krone"], 7,
         ["Київ", "Львів", "Одеса", "Дніпро", "Харків", "Рівне"], {"SIDE_LOAD": .7, "TOP_LOAD": .3, "STRAPS": .95, "GPS": .95}),
        ("Мега-трейлер 20 т", ["DAF XF 480 + Krone Mega Liner", "Volvo FH 500 + Schmitz Mega"], 2,
         ["Київ", "Львів"], {"SIDE_LOAD": .8, "STRAPS": 1, "GPS": 1}),
        ("Рефрижератор 3 т", ["Mercedes-Benz Atego 818 + Carrier", "Isuzu NQR + Thermo King", "Renault Master Ref"], 4,
         ["Київ", "Біла Церква", "Вінниця", "Одеса"], {"TEMP_LOGGER": .9, "GPS": .9, "TAIL_LIFT": .4}),
        ("Рефрижератор-напівпричіп 20 т", ["Scania R500 + Schmitz SKO Cool", "Volvo FH 500 + Chereau", "DAF XF 480 + Krone Cool Liner",
          "MAN TGX 18.510 + Lamberet"], 5,
         ["Київ", "Вінниця", "Одеса", "Львів", "Дніпро"], {"TEMP_LOGGER": 1, "GPS": 1}),
        ("Ізотермічний фургон 5 т", ["MAN TGL 10.220", "Iveco Eurocargo 100E"], 2,
         ["Київ", "Харків"], {"GPS": .8, "TAIL_LIFT": .5}),
        ("Бортова платформа 10 т", ["MAN TGS 26.360 з маніпулятором", "КрАЗ 5401 / MAN TGM", "Mercedes-Benz Axor 1833"], 3,
         ["Київ", "Дніпро", "Кропивницький"], {"CRANE": .6, "STRAPS": 1, "GPS": .7}),
        ("Низькорамний трал 40 т", ["Mercedes-Benz Actros 3351 + Goldhofer", "Volvo FH16 + Faymonville"], 2,
         ["Київ", "Кропивницький"], {"STRAPS": 1, "GPS": 1}),
        ("Автоцистерна 20 м³", ["MAN TGS 26.400 цистерна", "DAF CF 430 + Kässbohrer", "Volvo FM 420 + Feldbinder"], 3,
         ["Запоріжжя", "Миколаїв", "Дніпро"], {"GPS": 1}),
        ("Контейнеровоз 40 футів", ["Renault T 480 + Krone Box Liner", "DAF XF 450 + Schmitz SGF"], 2,
         ["Одеса", "Київ"], {"GPS": 1, "STRAPS": .8}),
    ]
    vin_chars = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
    used_plates, vehicles = set(), []
    for tname, models, n, bases, eqp in fleet:
        for k in range(n):
            base = bases[k % len(bases)]
            while True:
                plate = R.choice(REGION[base]) + f"{R.randint(1000, 9999)}" + "".join(R.choice(PLATE_LETTERS) for _ in range(2))
                if plate not in used_plates:
                    used_plates.add(plate)
                    break
            year = R.randint(2016, 2025)
            vin = "".join(R.choice(vin_chars) for _ in range(17))
            vid = one("""INSERT INTO vehicles (plate_number, vehicle_type_id, brand_model, manufacture_year, vin, base_city_id, mileage_km)
                         VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                      (plate, vt[tname][0], R.choice(models), year, vin, city[base],
                       (2026 - year) * R.randint(60, 120) * 1000))
            for code, p in eqp.items():
                if R.random() < p:
                    cur.execute("INSERT INTO vehicle_equipment VALUES (%s,%s)", (vid, eq[code]))
            vehicles.append(vid)

    # ---------------- водії ----------------
    lic_letters = "АВЕКМНОРСТХ"
    profile = [(["B", "C1", "C", "CE"], 16), (["B", "C1", "C"], 8), (["B", "C1"], 6), (["B"], 4)]
    drivers, used_lic = [], set()
    for cats, n in profile:
        for _ in range(n):
            female = R.random() < 0.06
            name = person(female)
            while True:
                lic = "".join(R.choice(lic_letters) for _ in range(3)) + f"{R.randint(100000, 999999)}"
                if lic not in used_lic:
                    used_lic.add(lic)
                    break
            exp = R.randint(2, 28) if "CE" in cats else R.randint(1, 20)
            adr = "CE" in cats and R.random() < 0.55 or ("C" in cats and R.random() < 0.25)
            valid = (NOW + timedelta(days=R.randint(200, 3000))).date()
            did = one("""INSERT INTO drivers (full_name, phone, license_number, license_valid_until, adr_certificate_until,
                                              experience_years, hired_at)
                         VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                      (name, phone(used_phones), lic, valid,
                       (NOW + timedelta(days=R.randint(60, 900))).date() if adr else None, exp,
                       (NOW - timedelta(days=R.randint(200, 365 * min(exp, 9)))).date()))
            for c in cats:
                cur.execute("INSERT INTO driver_licenses VALUES (%s,%s)", (did, c))
            drivers.append(did)
    # посвідчення, що спливає за тиждень (правило LICENSE_EXPIRED)
    cur.execute("UPDATE drivers SET license_valid_until = %s WHERE id = %s", ((NOW + timedelta(days=7)).date(), drivers[5]))
    # відпустки і лікарняні
    for did, a, b, reason in [(drivers[1], -3, 9, "Щорічна відпустка"), (drivers[9], 2, 6, "Лікарняний"),
                              (drivers[17], -1, 4, "Навчання (ADR-курси)"), (drivers[3], -45, -32, "Відпустка"),
                              (drivers[22], 8, 20, "Щорічна відпустка"), (drivers[12], -20, -14, "Лікарняний")]:
        cur.execute("INSERT INTO driver_unavailability (driver_id, date_from, date_to, reason) VALUES (%s,%s,%s,%s)",
                    (did, (NOW + timedelta(days=a)).date(), (NOW + timedelta(days=b)).date(), reason))

    # ---------------- шаблони вантажів ----------------
    # тип, опис, (к-сть), (вага), Д, Ш, В, t, ADR, штабелюється, шарів, крихкий, обладнання
    C = {
        "milk":   ("FOOD_COOL", "Молочна продукція на європалетах", (6, 18), (420, 650), 1.2, 0.8, 1.5, (2, 6), None, True, 2, False, ["TEMP_LOGGER"]),
        "yogurt": ("FOOD_COOL", "Йогурти та десерти", (4, 12), (300, 450), 1.2, 0.8, 1.4, (2, 6), None, True, 2, False, []),
        "cheese": ("FOOD_COOL", "Тверді сири в ящиках", (3, 10), (350, 600), 1.2, 0.8, 1.2, (4, 8), None, True, 2, False, []),
        "veg":    ("FOOD_COOL", "Овочі в ящиках на палетах", (8, 22), (350, 550), 1.2, 0.8, 1.6, (4, 8), None, True, 2, False, []),
        "frozen": ("FOOD_FROZEN", "Заморожене м’ясо птиці", (10, 26), (500, 780), 1.2, 0.8, 1.6, (-22, -18), None, True, 2, False, ["TEMP_LOGGER"]),
        "chilled_meat": ("FOOD_COOL", "Охолоджена свинина в ящиках", (6, 16), (450, 650), 1.2, 0.8, 1.5, (0, 4), None, True, 2, False, ["TEMP_LOGGER"]),
        "pharma": ("PHARMA", "Лікарські засоби в термобоксах", (2, 10), (120, 300), 1.2, 0.8, 1.2, (2, 8), None, False, 1, True, ["TEMP_LOGGER"]),
        "pharma_room": ("PHARMA", "Медичні вироби (+15…+25 °C)", (3, 12), (150, 350), 1.2, 0.8, 1.5, (15, 25), None, True, 2, False, []),
        "general": ("GENERAL", "Бакалія в коробах на палетах", (6, 24), (350, 700), 1.2, 0.8, 1.6, None, None, True, 2, False, []),
        "brick":  ("BUILDING", "Цегла облицювальна на піддонах", (8, 20), (950, 1150), 1.0, 1.0, 1.0, None, None, True, 2, False, ["CRANE"]),
        "rebar":  ("BUILDING", "Арматура А500С у пачках", (2, 8), (1500, 2000), 6.0, 0.4, 0.4, None, None, True, 3, False, ["STRAPS"]),
        "drywall": ("BUILDING", "Гіпсокартон у пачках", (10, 24), (600, 900), 2.5, 1.2, 0.5, None, None, True, 3, False, ["SIDE_LOAD"]),
        "cement": ("BUILDING", "Цемент М500 у мішках на піддонах", (12, 22), (1000, 1050), 1.2, 0.8, 1.2, None, None, False, 1, False, []),
        "jcb":    ("MACHINERY", "Екскаватор-навантажувач JCB 3CX", (1, 1), (8070, 8070), 5.62, 2.36, 2.88, None, None, False, 1, False, ["STRAPS"]),
        "harv":   ("MACHINERY", "Зернозбиральний комбайн (без жатки)", (1, 1), (16500, 16500), 10.5, 2.95, 3.45, None, None, False, 1, False, ["STRAPS"]),
        "tractor": ("MACHINERY", "Трактор John Deere 6155M", (1, 1), (7200, 7200), 5.0, 2.55, 3.0, None, None, False, 1, False, ["STRAPS"]),
        "parts":  ("GENERAL", "Запчастини для сільгосптехніки", (2, 8), (200, 500), 1.2, 0.8, 1.0, None, None, True, 2, False, []),
        "paint":  ("DANGEROUS", "Лакофарбові матеріали", (4, 14), (400, 700), 1.2, 0.8, 1.2, None, "3", True, 2, False, []),
        "gas":    ("DANGEROUS", "Балони з пропаном", (6, 16), (300, 500), 1.2, 0.8, 1.4, None, "2", False, 1, False, ["STRAPS"]),
        "diesel": ("FUEL", "Дизельне пальне ДП-Євро5", (1, 1), (13500, 15000), 5.0, 2.0, 1.8, None, "3", False, 1, False, []),
        "oil":    ("LIQUID", "Олія соняшникова нерафінована наливом", (1, 1), (14000, 16500), 5.0, 2.0, 1.8, None, None, False, 1, False, []),
        "seed":   ("GENERAL", "Насіння соняшнику в біг-бегах", (8, 20), (500, 900), 1.0, 1.0, 1.4, None, None, False, 1, False, []),
        "bags":   ("GENERAL", "Борошно в мішках на піддонах", (10, 22), (900, 1000), 1.2, 0.8, 1.3, None, None, True, 2, False, []),
        "fridge": ("FURNITURE", "Холодильники побутові", (10, 40), (60, 85), 0.7, 0.7, 1.9, None, None, False, 1, True, ["TAIL_LIFT"]),
        "tv":     ("FURNITURE", "Телевізори в коробках", (16, 48), (15, 30), 1.4, 0.2, 0.9, None, None, False, 1, True, []),
        "furn":   ("FURNITURE", "Офісні меблі в упаковці", (4, 14), (40, 120), 2.0, 0.9, 0.8, None, None, False, 1, True, ["TAIL_LIFT"]),
        "kitchen": ("FURNITURE", "Кухонні гарнітури в упаковці", (3, 10), (80, 160), 2.4, 0.7, 0.7, None, None, False, 1, True, []),
    }
    route_ids = {}

    def client_route(email):
        """Типові маршрути клієнта: 2–4 повторювані напрямки."""
        if email not in route_ids:
            base = city[client_info[email][0]]
            dests = [c for c in city.values() if c != base]
            R.shuffle(dests)
            route_ids[email] = []
            for d in dests[:R.randint(2, 4)]:
                out = R.random() < 0.75
                a, b = (base, d) if out else (d, base)
                route_ids[email].append(one("""INSERT INTO routes (client_id, origin_city_id, origin_address, dest_city_id, dest_address, distance_km)
                                               VALUES (%s,%s,%s,%s,%s,%s) RETURNING id""",
                                            (uid[email], a, address(), b, address(), dist[(a, b)])))
        return R.choice(route_ids[email])

    # ---------------- заявки ----------------
    plan = []
    for email, (base, prof, freq) in client_info.items():
        n = freq * 4 + R.randint(-1, 2)
        for _ in range(n):
            plan.append((R.uniform(-118, 14), email))
        # операційний пік: щільний графік на останні 9 днів і найближчий тиждень (для діаграми Ганта)
        for _ in range(freq * 4):
            plan.append((R.uniform(-9, 6), email))
    # рейси, що виконуються просто зараз (виїхали від 6 до 30 годин тому)
    for email in ["client@freight.ua", "supply@budmontazh.ua", "delivery@technomarket.ua", "sklad@freshmeat.ua", "shop@ecomarket.ua"]:
        plan.append((-R.uniform(0.25, 1.2), email))
    plan.sort()
    stats = {}

    def ts(x):
        return min(x, NOW)

    for day_off, email in plan:
        prof = client_info[email][1]
        key = R.choice(prof)
        route = client_route(email)
        cur.execute("SELECT distance_km FROM routes WHERE id=%s", (route,))
        km = float(cur.fetchone()[0])
        pickup = datetime.combine((NOW + timedelta(days=day_off)).date(), dtime(R.choice([6, 7, 8, 9, 10, 12, 14]), R.choice([0, 30])), KYIV)
        est_h = 2 + km / 62 + (km / 62 // 4.5) * 0.75 + max(0, -(-km / 62 // 9) - 1) * 11
        deliver_by = pickup + timedelta(hours=round(est_h + R.choice([3, 6, 10, 20, 30])))
        created = pickup - timedelta(hours=R.randint(18, 120))
        creator = R.choice(dispatchers) if R.random() < 0.4 else uid[email]
        cur.execute("SELECT set_config('app.user_id', %s, TRUE)", (str(creator),))
        t, desc, q, w, L, W, H, temp, adr, stack, layers, fragile, need = C[key]
        notes = R.choice([None, None, None, "Розвантаження з 8:00 до 17:00", "Попередній дзвінок за 1 год",
                          "В’їзд на територію за перепусткою", "Документи: ТТН у 4 примірниках"])
        rid = one("""INSERT INTO transport_requests (client_id, route_id, pickup_at, deliver_by, special_conditions, created_by, created_at)
                     VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                  (uid[email], route, pickup, deliver_by, notes, creator, ts(created)))
        qty, uw = R.randint(*q), (R.randint(*w) if w[0] != w[1] else w[0])
        qty = max(1, min(qty, int(20500 // uw)))          # не більше 20,5 т на заявку
        cur.execute("""INSERT INTO cargos (request_id, cargo_type_id, description, quantity, unit_weight_kg, length_m, width_m, height_m,
                                           temp_min_c, temp_max_c, adr_class, is_stackable, max_stack_layers, is_fragile)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (rid, ctype[t], desc, qty, uw, L, W, H,
                     temp and temp[0], temp and temp[1], adr, stack, layers, fragile))
        if key in ("general", "parts") and R.random() < 0.4:
            k2 = R.choice(["parts", "general"])
            t2, d2, q2, w2, L2, W2, H2, *_ = C[k2]
            cur.execute("""INSERT INTO cargos (request_id, cargo_type_id, description, quantity, unit_weight_kg, length_m, width_m, height_m)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""", (rid, ctype[t2], d2, R.randint(*q2), R.randint(*w2), L2, W2, H2))
        for code in need:
            if code == "CRANE" and qty * uw > 9500:     # маніпулятор є лише на 10-тонних платформах
                continue
            if R.random() < 0.7:
                cur.execute("INSERT INTO request_equipment VALUES (%s,%s)", (rid, eq[code]))

        # життєвий цикл
        disp = R.choice(dispatchers)
        stamps = [created]
        horizon = (pickup - NOW).total_seconds() / 3600
        if horizon > 24 * 8:
            final = R.choice(["NEW", "NEW", "WAITING"])
        elif horizon > 0:
            final = R.choice(["WAITING", "ASSIGNED", "ASSIGNED", "ASSIGNED", "NEW"])
        else:
            final = "DONE" if R.random() > 0.07 else "CANCELLED"
        if final != "NEW":
            cur.execute("SELECT fn_change_status(%s,'WAITING',%s,%s)", (rid, disp, "Перевірено диспетчером"))
            stamps.append(created + timedelta(hours=R.randint(1, 6)))
        if final == "CANCELLED":
            cur.execute("SELECT fn_change_status(%s,'CANCELLED',%s,%s)", (rid, disp,
                        R.choice(["Клієнт відмовився від перевезення", "Перенесено, буде нова заявка", "Вантаж не готовий"])))
            stamps.append(stamps[-1] + timedelta(hours=R.randint(2, 20)))
        elif final in ("ASSIGNED", "DONE"):
            cur.execute("SAVEPOINT a")
            try:
                cur.execute("SELECT fn_auto_assign(%s,%s)", (rid, disp))
                stamps.append(stamps[-1] + timedelta(hours=R.randint(1, 8)))
                cur.execute("SELECT planned_start, planned_end FROM assignments WHERE request_id=%s AND is_active", (rid,))
                p_start, p_end = cur.fetchone()
                if final == "DONE":
                    if p_end > NOW:          # рейс ще триває
                        final = "IN_TRANSIT" if p_start < NOW else "ASSIGNED"
                    if final in ("IN_TRANSIT", "DONE"):
                        cur.execute("SELECT fn_change_status(%s,'IN_TRANSIT',%s,'Вантаж завантажено, рейс розпочато')", (rid, disp))
                        a_start = p_start + timedelta(minutes=R.randint(-20, 40))
                        stamps.append(a_start)
                    if final == "DONE":
                        cur.execute("SELECT fn_change_status(%s,'DONE',%s,'Вантаж доставлено, документи підписано')", (rid, disp))
                        late = R.random() < 0.08
                        a_end = (deliver_by + timedelta(minutes=R.randint(30, 300))) if late else \
                                min(p_end + timedelta(minutes=R.randint(-60, 90)), deliver_by - timedelta(minutes=R.randint(10, 120)))
                        a_end = max(a_end, a_start + timedelta(hours=1))
                        stamps.append(a_end)
                        cur.execute("UPDATE assignments SET actual_start=%s, actual_end=%s WHERE request_id=%s AND is_active",
                                    (ts(a_start), ts(a_end), rid))
                    elif final == "IN_TRANSIT":
                        cur.execute("UPDATE assignments SET actual_start=%s WHERE request_id=%s AND is_active", (ts(a_start), rid))
            except psycopg2.Error:
                cur.execute("ROLLBACK TO SAVEPOINT a")
                if pickup < NOW + timedelta(hours=12):   # у минулому — заявку скасовано
                    cur.execute("SELECT fn_change_status(%s,'CANCELLED',%s,%s)",
                                (rid, disp, "Не знайдено вільного транспорту на потрібні дати"))
                    stamps.append(stamps[-1] + timedelta(hours=R.randint(2, 12)))
                    final = "CANCELLED"
                else:
                    final = "WAITING"
        # реалістичні часові позначки історії
        cur.execute("SELECT id FROM status_history WHERE request_id=%s ORDER BY id", (rid,))
        hids = [r[0] for r in cur.fetchall()]
        prev = None
        for hid, st in zip(hids, stamps):
            st = ts(st) if prev is None or ts(st) > prev else prev + timedelta(minutes=5)
            cur.execute("UPDATE status_history SET changed_at=%s, changed_by=COALESCE(changed_by,%s) WHERE id=%s", (st, disp, hid))
            prev = st
        cur.execute("UPDATE assignments SET assigned_at=%s WHERE request_id=%s", (ts(stamps[2]) if len(stamps) > 2 else ts(created), rid))
        cur.execute("UPDATE transport_requests SET updated_at=%s WHERE id=%s", (prev or ts(created), rid))

    # ТЗ на ремонті і списаний (без майбутніх рейсів)
    cur.execute("""UPDATE vehicles SET status='maintenance', notes='Планове ТО: заміна гальмівних колодок і мастила'
                   WHERE id = (SELECT v.id FROM vehicles v WHERE NOT EXISTS (SELECT 1 FROM assignments a JOIN transport_requests r ON r.id=a.request_id
                               WHERE a.vehicle_id=v.id AND a.is_active AND r.status_id IN (status_id('ASSIGNED'), status_id('IN_TRANSIT')))
                               AND v.vehicle_type_id = (SELECT id FROM vehicle_types WHERE name='Рефрижератор 3 т') ORDER BY v.id LIMIT 1)""")
    cur.execute("""UPDATE vehicles SET status='decommissioned', notes='Списано: граничний пробіг, продано на запчастини'
                   WHERE id = (SELECT v.id FROM vehicles v WHERE NOT EXISTS (SELECT 1 FROM assignments a JOIN transport_requests r ON r.id=a.request_id
                               WHERE a.vehicle_id=v.id AND a.is_active AND r.status_id IN (status_id('ASSIGNED'), status_id('IN_TRANSIT')))
                               AND v.manufacture_year = (SELECT MIN(manufacture_year) FROM vehicles) ORDER BY v.id LIMIT 1)""")
    conn.commit()
    cur.execute("""SELECT s.name, COUNT(r.id) FROM request_statuses s LEFT JOIN transport_requests r ON r.status_id=s.id
                   GROUP BY s.id ORDER BY s.sort_order""")
    out = cur.fetchall()
    cur.execute("SELECT 'Клієнтів', COUNT(*) FROM users WHERE role_id=(SELECT id FROM roles WHERE code='client') UNION ALL "
                "SELECT 'ТЗ', COUNT(*) FROM vehicles UNION ALL SELECT 'Водіїв', COUNT(*) FROM drivers UNION ALL "
                "SELECT 'Маршрутів', COUNT(*) FROM routes")
    return out + cur.fetchall()
