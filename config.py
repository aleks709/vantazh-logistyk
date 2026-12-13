"""
config.py — налаштування з файлу config.env (якщо є) та змінних середовища.
Паролі й секретний ключ не зберігаються в коді: config.env створюється при першому
розгортанні з випадковими значеннями і не потрапляє в репозиторій (.gitignore).
"""
import os
import secrets
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENV_FILE = HERE / "config.env"

DEFAULTS = {
    "PGHOST": "localhost",
    "PGPORT": "5433",
    "PGSUPERUSER": "",                 # порожньо — ім'я користувача ОС
    "DB_NAME": "freight_transport",
    "DB_OWNER": "freight_admin",
    "APP_PORT": "5050",
}


def _read_env_file():
    data = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                data[k.strip()] = v.strip()
    return data


def ensure_env_file():
    """Створити config.env із випадковими паролями, якщо його ще немає."""
    if ENV_FILE.exists():
        return
    lines = ["# Згенеровано автоматично. Не публікуйте цей файл.",
             *(f"{k}={v}" for k, v in DEFAULTS.items()),
             f"DB_OWNER_PASSWORD={secrets.token_urlsafe(12)}",
             f"APP_DB_PASSWORD={secrets.token_urlsafe(12)}",
             f"REPORT_DB_PASSWORD={secrets.token_urlsafe(12)}",
             f"SECRET_KEY={secrets.token_hex(32)}"]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        ENV_FILE.chmod(0o600)
    except OSError:
        pass


def get(key, default=None):
    return os.environ.get(key) or _read_env_file().get(key) or DEFAULTS.get(key) or default


def app_dsn():
    return os.environ.get("FREIGHT_DB_DSN") or (
        f"host={get('PGHOST')} port={get('PGPORT')} dbname={get('DB_NAME')} "
        f"user=freight_app password={get('APP_DB_PASSWORD', '')}")
