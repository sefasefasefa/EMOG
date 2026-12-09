<#
.SYNOPSIS
    Piper TTS motorunu ve Turkce (tr_TR-dfki-medium) ses modelini kurar.
.DESCRIPTION
    Piper Windows ikili dosyasini ve Turkce ses modelini
    services/storyboard-engine/vendor/piper altina indirir ve dogrular.

    Betik idempotenttir: gecerli dosyalar zaten mevcutsa yeniden indirmez,
    dogrulama adimlarini yine de calistirir. Yonetici yetkisi GEREKMEZ;
    kurulum repo icindeki vendor/ dizinine yapilir.

    Not: Turkce mesajlar ASCII karakterlerle yazilmistir. Windows PowerShell 5.1,
    BOM'suz UTF-8 dosyalari ANSI olarak okuyup karakterleri bozabilecegi icin
    bu dosya bilincli olarak ASCII'dir.
.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/setup_piper.ps1
#>

[CmdletBinding()]
param(
    [string]$PiperVersion = "2023.11.14-2",
    [string]$ModelBaseUrl = "https://huggingface.co/rhasspy/piper-voices/resolve/main/tr/tr_TR/dfki/medium",
    [switch]$Force
)

$ErrorActionPreference = "Stop"

# Yol coezlemesi: scriptin konumundan turetilir, mevcut dizinden degil.
# Boylece script hangi dizinden cagrilirsa cagrilsin dogru yere kurar.
$repoRoot = Split-Path -Parent $PSScriptRoot
$vendorRoot = Join-Path $repoRoot "services/storyboard-engine/vendor"
$piperDir = Join-Path $vendorRoot "piper"
$modelsDir = Join-Path $piperDir "models"

$zipUrl = "https://github.com/rhasspy/piper/releases/download/$PiperVersion/piper_windows_amd64.zip"
$modelName = "tr_TR-dfki-medium.onnx"
$modelUrl = "$ModelBaseUrl/$modelName"
$modelConfigUrl = "$ModelBaseUrl/$modelName.json"

$exePath = Join-Path $piperDir "piper.exe"
$modelPath = Join-Path $modelsDir $modelName
$modelConfigPath = Join-Path $modelsDir "$modelName.json"

# Minimum beklenen boyutlar (bayt).
$minExeBytes = 100KB
$minModelBytes = 50MB
$minConfigBytes = 1KB

function Test-FileSize {
    param(
        [Parameter(Mandatory = $true)][string]$Path,
        [Parameter(Mandatory = $true)][long]$MinBytes
    )
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { return $false }
    return ((Get-Item -LiteralPath $Path).Length -ge $MinBytes)
}

function Get-RemoteFile {
    param(
        [Parameter(Mandatory = $true)][string]$Uri,
        [Parameter(Mandatory = $true)][string]$OutFile
    )
    Write-Host "   Indiriliyor: $Uri" -ForegroundColor Cyan
    Invoke-WebRequest -Uri $Uri -OutFile $OutFile -UseBasicParsing
}

Write-Host "1. Piper Turkce ses modeli kuruluyor..." -ForegroundColor Cyan
try {
    New-Item -ItemType Directory -Force -Path $modelsDir | Out-Null
}
catch {
    Write-Error "Hedef dizin olusturulamadi: $($_.Exception.Message)"
    exit 1
}

# --- Piper ikilisi ---
if ($Force -or -not (Test-FileSize -Path $exePath -MinBytes $minExeBytes)) {
    $zipPath = Join-Path ([System.IO.Path]::GetTempPath()) ("piper-" + [guid]::NewGuid().ToString("N") + ".zip")
    try {
        Get-RemoteFile -Uri $zipUrl -OutFile $zipPath
        Write-Host "   Zip aciliyor..." -ForegroundColor Cyan
        # Zipin kokunde 'piper/' klasoru var; vendor/ altina acilinca
        # vendor/piper/piper.exe elde edilir.
        Expand-Archive -LiteralPath $zipPath -DestinationPath $vendorRoot -Force
    }
    catch {
        Write-Error "Piper indirme veya acma hatasi: $($_.Exception.Message)"
        exit 1
    }
    finally {
        if (Test-Path -LiteralPath $zipPath) {
            Remove-Item -LiteralPath $zipPath -Force -ErrorAction SilentlyContinue
        }
    }
}
else {
    Write-Host "   piper.exe zaten mevcut, indirme atlandi." -ForegroundColor Yellow
}

# --- Turkce ses modeli ---
if ($Force -or -not (Test-FileSize -Path $modelPath -MinBytes $minModelBytes)) {
    try {
        Get-RemoteFile -Uri $modelUrl -OutFile $modelPath
    }
    catch {
        Write-Error "Ses modeli indirilemedi ($modelUrl): $($_.Exception.Message)"
        exit 1
    }
}
else {
    Write-Host "   $modelName zaten mevcut, indirme atlandi." -ForegroundColor Yellow
}

if ($Force -or -not (Test-FileSize -Path $modelConfigPath -MinBytes $minConfigBytes)) {
    try {
        Get-RemoteFile -Uri $modelConfigUrl -OutFile $modelConfigPath
    }
    catch {
        Write-Error "Model yapilandirmasi indirilemedi ($modelConfigUrl): $($_.Exception.Message)"
        exit 1
    }
}
else {
    Write-Host "   $modelName.json zaten mevcut, indirme atlandi." -ForegroundColor Yellow
}

# --- 2. Boyut dogrulamasi ---
Write-Host "2. Dosya boyutlari dogrulaniyor..." -ForegroundColor Cyan
$checks = @(
    @{ Path = $exePath; Min = $minExeBytes; Name = "piper.exe" },
    @{ Path = $modelPath; Min = $minModelBytes; Name = $modelName },
    @{ Path = $modelConfigPath; Min = $minConfigBytes; Name = "$modelName.json" }
)
foreach ($check in $checks) {
    if (-not (Test-FileSize -Path $check.Path -MinBytes $check.Min)) {
        $actual = 0
        if (Test-Path -LiteralPath $check.Path -PathType Leaf) {
            $actual = (Get-Item -LiteralPath $check.Path).Length
        }
        Write-Error "$($check.Name) dogrulamasi basarisiz: beklenen en az $($check.Min) bayt, bulunan $actual bayt."
        exit 1
    }
    $size = (Get-Item -LiteralPath $check.Path).Length
    Write-Host ("   {0}: {1} bayt" -f $check.Name, $size) -ForegroundColor Green
}

# --- 3. Calisma zamani dogrulamasi ---
# piper.exe yaninda onnxruntime.dll, espeak-ng.dll ve piper_phonemize.dll
# bulunmalidir; bunlar yoksa surec hic baslamaz.
#
# piper.exe kullanim metnini stderr'e yazar ve cikis kodu 0 doner. Dogrudan
# `& $exePath --help 2>&1` cagrisinda PowerShell bu stderr'i bir hata kaydina
# cevirir; $ErrorActionPreference = "Stop" ile calistirildiginda hata
# sonlanir ve calisan bir binary "hata" gibi gorunur. Bu yuzden Start-Process
# ile stdout ve stderr ayri dosyalara yonlendirilir: yonlendirme isletim
# sistemi seviyesinde olur, PowerShell hata akisina hic girmez.
Write-Host "3. Piper calisma zamani dogrulaniyor..." -ForegroundColor Cyan
$helpOutPath = Join-Path ([System.IO.Path]::GetTempPath()) ("piper-help-out-" + [guid]::NewGuid().ToString("N") + ".txt")
$helpErrPath = Join-Path ([System.IO.Path]::GetTempPath()) ("piper-help-err-" + [guid]::NewGuid().ToString("N") + ".txt")
$helpText = ""
$helpExit = $null
try {
    $helpProcess = Start-Process -FilePath $exePath -ArgumentList "--help" -NoNewWindow -Wait -PassThru `
        -RedirectStandardOutput $helpOutPath -RedirectStandardError $helpErrPath
    $helpExit = $helpProcess.ExitCode
    foreach ($capturedPath in @($helpOutPath, $helpErrPath)) {
        if (Test-Path -LiteralPath $capturedPath) {
            $helpText += (Get-Content -LiteralPath $capturedPath -Raw -ErrorAction SilentlyContinue)
        }
    }
}
catch {
    Write-Error "piper.exe calistirilamadi (eksik DLL olabilir): $($_.Exception.Message)"
    exit 1
}
finally {
    foreach ($capturedPath in @($helpOutPath, $helpErrPath)) {
        if (Test-Path -LiteralPath $capturedPath) {
            Remove-Item -LiteralPath $capturedPath -Force -ErrorAction SilentlyContinue
        }
    }
}
if ($null -ne $helpExit -and $helpExit -ne 0 -and [string]::IsNullOrWhiteSpace($helpText)) {
    Write-Error "piper.exe --help basarisiz, cikis kodu: $helpExit."
    exit 1
}
if ($null -ne $helpExit -and $helpExit -ne 0) {
    Write-Host "   piper.exe --help sifir olmayan bir cikis kodu dondurdu ($helpExit) ama kullanim metni yazdi; kabul ediliyor." -ForegroundColor Yellow
}
Write-Host "   piper.exe --help calisti (cikis kodu: $helpExit)." -ForegroundColor Green

Write-Host "Piper kurulumu tamamlandi" -ForegroundColor Green
Write-Host "   Motor:   $exePath"
Write-Host "   Model:   $modelPath"
Write-Host "   Yapilandirma: $modelConfigPath"
exit 0
