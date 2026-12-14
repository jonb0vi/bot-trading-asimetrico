@echo off
cd /d "%~dp0"
echo Actualizando estado del bot (modo paper-local sin claves)...
python bot_testnet.py --paper-local
echo Abriendo dashboard en http://127.0.0.1:8765/dashboard/ ...
start "" "http://127.0.0.1:8765/dashboard/"
python -m http.server 8765 --bind 127.0.0.1
