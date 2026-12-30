@echo off
cd /d "%~dp0"
py -3.11 -m venv .build-venv
if errorlevel 1 goto failed
.build-venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 goto failed
.build-venv\Scripts\python.exe -m pip install -r requirements-deploy.txt
if errorlevel 1 goto failed
.build-venv\Scripts\python.exe deploy\build_offline.py %*
if errorlevel 1 goto failed
exit /b 0
:failed
echo Build belum berhasil. Periksa pesan di atas.
pause
exit /b 1
