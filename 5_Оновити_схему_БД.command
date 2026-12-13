#!/bin/bash
cd "$(dirname "$0")"
B=$'\e[1;36m'; X=$'\e[0m'
deps() { python3 -c "import flask, psycopg2, waitress, pytest" 2>/dev/null || { echo "Встановлюю бібліотеки Python…"; python3 -m pip install --user --quiet -r requirements.txt; }; }
pause() { echo; read -n 1 -s -r -p "Натисніть будь-яку клавішу, щоб закрити вікно…"; }
# Застосувати нові міграції без втрати даних
clear; deps; python3 migrate.py; echo; python3 migrate.py --status; pause
