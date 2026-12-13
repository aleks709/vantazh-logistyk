#!/bin/bash
cd "$(dirname "$0")"
B=$'\e[1;36m'; X=$'\e[0m'
deps() { python3 -c "import flask, psycopg2, waitress, pytest" 2>/dev/null || { echo "Встановлюю бібліотеки Python…"; python3 -m pip install --user --quiet -r requirements.txt; }; }
pause() { echo; read -n 1 -s -r -p "Натисніть будь-яку клавішу, щоб закрити вікно…"; }
# Практична перевірка алгоритму підбору (5–15 хвилин). Робочі дані не змінюються.
clear; deps; python3 benchmark.py; pause
