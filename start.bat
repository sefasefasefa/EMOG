@echo off
title EMOG Auto Start
echo.
echo =========================================
echo EMOG - Automatic Start (One-Click)
echo =========================================
echo.

REM --- WhatsApp Service ---
cd /d "C:\Users\Administrator\Desktop\emog\whatsapp_service"
if not exist node_modules (
    echo WhatsApp modulleri kuruluyor... (bir kez)
    npm install >nul
)
REM Kontrol - yalnızca BU servisi ara; başka node.exe (server.mjs vb.)
REM çalışıyorsa eski kod açık kalmasın. Kod dosyası process'ten yeniyse
REM eski servisi kapatıp güncel kodla yeniden başlat.
powershell -NoProfile -Command "$p = Get-CimInstance Win32_Process -Filter 'Name=''node.exe''' | Where-Object { $_.CommandLine -like '*index.js*' -and $_.CommandLine -notlike '*server.mjs*' } | Sort-Object CreationDate -Descending | Select-Object -First 1; if ($p -and $p.CreationDate -ge (Get-Item 'C:\Users\Administrator\Desktop\emog\whatsapp_service\src\index.js').LastWriteTime) { exit 0 }; if ($p) { Stop-Process -Id $p.ProcessId -Force }; exit 1"
if %errorlevel% neq 0 (
    echo WhatsApp servisi güncel kodla başlatılıyor...
    start "" node src\index.js
) else (
    echo WhatsApp servisi zaten güncel kodla çalışıyor.
)

REM --- Django Server ---
cd /d "C:\Users\Administrator\Desktop\emog"
if not exist venv\Scripts\python.exe (
    echo HATA: Python ortamı bulunamıyor!
    pause
    exit /b 1
)
tasklist 2>nul | find "python.exe" >nul
if %errorlevel% neq 0 (
    echo Django başlatılıyor...
    venv\Scripts\python.exe -m waitress --host=0.0.0.0 --port=8000 --threads=4 emog_project.wsgi:application
) else (
    echo Django sunucusu zaten çalışıyor.
)

REM --- Tarayıcı Aç ---
echo.
echo Tarayıcı WhatsApp sayfası açılıyor...
start "" "http://127.0.0.1:8000/whatsapp/"

echo.
echo =========================================
echo HAZIR! Tarayıcı açıldı.
echo.
echo "WhatsApp sayfında 'QR Kodunu Oluştur' butonuna basın."
echo "Telefonuyla QR tarayın - bağlanana kadar bekleyin."
echo.
echo Sunucular:
echo - WhatsApp: http://127.0.0.1:3002
echo - Django:   http://127.0.0.1:8000
echo.
pause