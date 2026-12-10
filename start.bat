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

REM --- Storyboard Motoru (Rust, moduler: services\storyboard-engine) ---
REM Tek basina da calistirilabilir: cd services\storyboard-engine ^&^& cargo run --release
cd /d "C:\Users\Administrator\Desktop\emog"
set "ENGINE_DIR=services\storyboard-engine"
set "ENGINE_BIN=%ENGINE_DIR%\target\release\storyboard-engine.exe"
set "ENGINE_ADDR=127.0.0.1:8791"
for /f "tokens=1,* delims==" %%a in ('findstr /B /C:"EMOG_STORYBOARD_BIND=" .env 2^>nul') do set "ENGINE_ADDR=%%b"
echo Storyboard motoru kontrol ediliyor (%ENGINE_ADDR%)...
REM Eski motor proseslerini kapat (sorgu prosesinin kendisi $PID ile haric)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*storyboard-engine*' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
REM Piper TTS (idempotent; yoksa SAPI fallback)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\setup_piper.ps1 >nul 2>&1
if not exist "%ENGINE_BIN%" (
    where cargo >nul 2>&1 && (cd /d "%ENGINE_DIR%" && cargo build --release --offline) || echo UYARI: motor derlenemedi, atlaniyor.
)
if exist "%ENGINE_BIN%" (
    for /f "tokens=1,* delims==" %%a in ('findstr /B /C:"EMOG_STORYBOARD_ENGINE_TOKEN=" /C:"EMOG_STORYBOARD_FFMPEG=" .env 2^>nul') do set "%%a=%%b"
    set "EMOG_STORYBOARD_BIND=%ENGINE_ADDR%"
    start "" /min "%ENGINE_BIN%"
    echo Storyboard motoru baslatildi, health bekleniyor...
    powershell -NoProfile -Command "$ok=$false; for($i=0;$i -lt 30;$i++){ try { Invoke-WebRequest -Uri 'http://%ENGINE_ADDR%/v1/health' -UseBasicParsing -TimeoutSec 2 | Out-Null; $ok=$true; break } catch { Start-Sleep -Seconds 1 } }; if($ok){ Write-Output 'READY' } else { Write-Output 'NOTREADY' }" > engine_health.tmp 2>nul
    set /p ENGINE_HEALTH=<engine_health.tmp
    del engine_health.tmp >nul 2>&1
    if "%ENGINE_HEALTH%"=="READY" (echo Storyboard motoru hazir: http://%ENGINE_ADDR%/v1/health) else (echo UYARI: motor health kontrolunden gecemedi - Django yine de baslar.)
) else (
    echo UYARI: storyboard-engine binary yok - motor kapali (Studio'da 'motor kapali' gorunur).
)

REM --- Django Server ---
cd /d "C:\Users\Administrator\Desktop\emog"
if not exist .venv\Scripts\python.exe (
    echo HATA: Python ortamı (.venv) bulunamıyor!
    pause
    exit /b 1
)
REM Eski waitress/emog proseslerini kapat (sorgu prosesinin kendisi $PID ile haric)
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*emog_project.wsgi*' -and $_.ProcessId -ne $PID } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }" >nul 2>&1
timeout /t 2 /nobreak >nul
echo Bagimliliklar kontrol ediliyor...
.venv\Scripts\python.exe setup_dependencies.py || echo UYARI: bagimlilik kontrolu atlandi.
.venv\Scripts\python.exe -X utf8 manage.py collectstatic --noinput >nul 2>&1
echo Django baslatiliyor (port 8002)...
start "" /min .venv\Scripts\python.exe -m waitress --host=0.0.0.0 --port=8002 --threads=12 emog_project.wsgi:application

REM --- Tarayıcı Aç ---
echo.
echo Tarayıcı açılıyor...
start "" "http://127.0.0.1:8002/studio/"

echo.
echo =========================================
echo HAZIR! Tarayıcı açıldı.
echo.
echo Sunucular:
echo - WhatsApp:          http://127.0.0.1:3002
echo - Django:            http://127.0.0.1:8002
echo - Storyboard motoru: http://127.0.0.1:8791/v1/health
echo.
pause