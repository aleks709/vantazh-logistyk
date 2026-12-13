# ВантажЛогістик — ІС управління вантажними перевезеннями

Курсова робота. Вебсайт на **Python Flask + PostgreSQL** для обробки заявок на перевезення, обліку автопарку
і водіїв з **автоматичним підбором транспортного засобу за бізнес-правилами**. Уся логіка підбору
та контроль цілісності реалізовані в базі даних: множинні SQL-функції, 9 тригерів, обмеження CHECK і EXCLUDE,
ролі з мінімальними правами.

## Розгортання
1. Встановіть **Python 3.10+** з [python.org](https://www.python.org/downloads/) (у Windows позначте «Add Python to PATH»).
2. Встановіть **PostgreSQL 14+**: на macOS — [Postgres.app](https://postgresapp.com/) (порт 5433), у Windows — інсталятор
   [EnterpriseDB](https://www.postgresql.org/download/windows/) (порт 5432, запам’ятайте пароль користувача `postgres`), у Linux — пакети `postgresql` і `postgresql-contrib`.
3. Завантажте код: **Code → Download ZIP** на цій сторінці й розпакуйте, або `git clone https://github.com/aleks709/vantazh-logistyk`.
4. Відкрийте термінал у папці проєкту й встановіть бібліотеки:
   ```bash
   pip install -r requirements.txt
   ```
5. Створіть базу даних і тестові дані:
   ```bash
   python setup_db.py --reset
   ```
   Скрипт створить файл `config.env` з випадковими паролями ролей БД, застосує міграції `migrations/V001…V009` і заповнить демо-дані.
   Якщо PostgreSQL слухає порт 5432 (Windows, Linux), впишіть у `config.env` `PGPORT=5432`, `PGSUPERUSER=postgres`,
   `PGPASSWORD=<ваш пароль>` і повторіть команду.
6. Запустіть сайт і відкрийте http://127.0.0.1:5050:
   ```bash
   python app.py
   ```
7. Увійдіть (пароль `demo123`): `dispatcher@freight.ua`, `admin@freight.ua`, `client@freight.ua`.
8. Автотести: `python -m pytest -v tests` (45 тестів).

На macOS кроки 4–8 можна виконати подвійним кліком у Finder:
`1_setup_db.command` (база), `2_run_site.command` (сайт), `3_benchmark.command` (перевірка алгоритму),
`4_run_tests.command` (автотести), `5_migrate_db.command` (нові міграції без втрати даних).

### Що може піти не так
| Повідомлення | Що робити |
|---|---|
| `connection refused` / `could not connect` | PostgreSQL не запущено або інший порт: у `config.env` вкажіть `PGPORT=5432` (Windows, Linux) чи `5433` (Postgres.app) |
| `password authentication failed` | у `config.env` вкажіть `PGSUPERUSER=postgres` і `PGPASSWORD=<пароль, заданий під час встановлення>` |
| `extension "btree_gist" is not available` | встановіть `postgresql-contrib` (Linux); у Postgres.app і EnterpriseDB він уже є |
| `ModuleNotFoundError: flask` / `psycopg2` | повторіть `pip install -r requirements.txt` тим самим `python`, яким запускаєте сайт |
| `Address already in use` (порт 5050) | сайт уже запущено: закрийте попереднє вікно або змініть `APP_PORT` у `config.env` |
| «Форма застаріла» після перезапуску | оновіть сторінку: CSRF-токен прив’язаний до сесії |

## Окремі сторінки
- **Завантаженість** (`/fleet/schedule`, для диспетчера й адміністратора) — діаграма Ганта на 3, 7 або 14 днів: рейс кожної машини,
  подача заштрихована, лінія «зараз», відсоток часу в рейсах і найдовше вільне вікно. Рахує функція БД `fn_fleet_load`.
- **Відстеження** (`/t/<токен>`, без входу) — сторінка для отримувача вантажу; посилання копіюється з картки заявки.

## Структура
| Шлях | Призначення |
|---|---|
| `migrations/V001…V009` | міграції схеми: таблиці й обмеження, движок правил, тригери, представлення, довідники, ролі, триграмний пошук, посилання для відстеження вантажу (V008), завантаженість автопарку на мультидіапазонах (V009) |
| `migrate.py` | механізм міграцій (таблиця `schema_migrations`, контрольні суми SHA-256) |
| `setup_db.py`, `seed.py` | розгортання і реалістичні тестові дані |
| `app.py`, `db.py`, `config.py` | вебзастосунок (CSRF, обмеження спроб входу, безпечні заголовки) |
| `templates/`, `static/` | інтерфейс: HTML, CSS, JavaScript, шрифти Onest і Unbounded (SIL OFL), PWA |
| `tests/` | автотести pytest |
| `benchmark.py` | практична перевірка алгоритму |
