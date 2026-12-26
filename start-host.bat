@echo off
cd /d "%~dp0"
python lan_pack_server.py --port 8080 --guard-config ..\scripted-server\config\romchicguard\server.json --guard-config ..\waiting-server\config\romchicguard\server.json
pause
