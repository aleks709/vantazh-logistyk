#!/bin/bash
cd "$(dirname "$0")"
B=$'\e[1;36m'; X=$'\e[0m'
deps() { python3 -c "import flask, psycopg2, waitress, pytest" 2>/dev/null || { echo "Встановлюю бібліотеки Python…"; python3 -m pip install --user --quiet -r requirements.txt; }; }
pause() { echo; read -n 1 -s -r -p "Натисніть будь-яку клавішу, щоб закрити вікно…"; }
# Запуск сайту. Зупинити: Ctrl+C або закрити це вікно.
clear; echo "${B}═══ ВантажЛогістик ═══${X}"; deps
OLD=$(lsof -ti tcp:5050 2>/dev/null)
[ -n "$OLD" ] && { echo "Зупиняю попередній запуск сайту (PID $OLD)"; kill $OLD; sleep 1; }
echo "Сайт: http://127.0.0.1:5050   (демо-пароль demo123: dispatcher@freight.ua, admin@freight.ua, client@freight.ua)"
(sleep 2; open "http://127.0.0.1:5050") &
python3 app.py
