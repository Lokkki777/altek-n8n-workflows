#!/usr/bin/env bash
# Однокомандный деплой пайплайна оценки потенциала АЛТЭК на VDS.
# Запуск (веб-терминал панели NetAngels или SSH, root):
#   curl -fsSL https://raw.githubusercontent.com/Lokkki777/altek-n8n-workflows/main/tools/potential/deploy.sh | bash
set -uo pipefail
RAW="https://raw.githubusercontent.com/Lokkki777/altek-n8n-workflows/main/tools/potential"
TGT=/srv/altek/tools/potential
DATA=/srv/altek/Оценка_клиентов

echo "== 1/5 Папки =="
mkdir -p "$TGT" "$DATA/вход" "$DATA/выход" && echo "OK: $TGT, $DATA/{вход,выход}"

echo "== 2/5 Скачивание скрипта из GitHub =="
curl -fsSL "$RAW/altek_potential.py" -o "$TGT/altek_potential.py" \
  && curl -fsSL "$RAW/requirements.txt" -o "$TGT/requirements.txt" \
  && echo "OK" || { echo "FAIL: нет доступа к raw.githubusercontent.com — загрузите файлы вручную через filebrowser в $TGT"; exit 1; }

echo "== 3/5 Зависимости =="
python3 -c "import requests, openpyxl" 2>/dev/null && echo "уже есть" || {
  apt-get update -qq && apt-get install -y -qq python3-requests python3-openpyxl >/dev/null 2>&1
  python3 -c "import requests, openpyxl" 2>/dev/null || pip3 install --break-system-packages -q requests openpyxl
}
command -v crontab >/dev/null || apt-get install -y -qq cron >/dev/null 2>&1
python3 -c "import requests, openpyxl" && echo "OK: requests + openpyxl"

echo "== 4/5 Права и секреты =="
chown -R 1000:1000 "$TGT" "$DATA"
if [ -f /srv/altek/.secrets.json ]; then
  chown 1000:1000 /srv/altek/.secrets.json && chmod 600 /srv/altek/.secrets.json
  grep -q '"dadata_token"' /srv/altek/.secrets.json \
    && echo "DaData ключ: найден" \
    || echo "DaData ключ: НЕТ — работаем только на ГИР БО. Когда будет: добавить \"dadata_token\": \"КЛЮЧ\" в /srv/altek/.secrets.json"
else
  echo "ВНИМАНИЕ: /srv/altek/.secrets.json не найден"
fi

echo "== 5/5 Самотест ГИР БО =="
if python3 "$TGT/altek_potential.py" --selftest; then
  ( crontab -l 2>/dev/null | grep -v altek_potential; \
    echo "0 7 * * * cd $DATA/вход && for f in *.xlsx; do [ -f \"\$f\" ] && python3 $TGT/altek_potential.py --input \"\$f\" --out \"$DATA/выход/\$(date +\%F)_\$f\" && mv \"\$f\" \"$DATA/вход/обработано_\$f\"; done >> $DATA/pipeline.log 2>&1" ) | crontab -
  echo "CRON: установлен, ежедневно 07:00 по времени сервера"
  echo "==============================================="
  echo "ГОТОВО. Кладите xlsx со столбцом «ИНН» в: $DATA/вход"
  echo "Результат на следующее утро в: $DATA/выход (и дублируйте в сводную вручную)"
else
  echo "САМОТЕСТ НЕ ПРОШЁЛ — cron НЕ ставлю. Скопируйте вывод выше и пришлите в чат."
fi
