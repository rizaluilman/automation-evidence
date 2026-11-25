@echo off
setlocal enabledelayedexpansion
title Automation Upload Scenario dan Evidence v3
cd /d "%~dp0"

:: ============================================================
:: 1. Deteksi Python yang benar-benar bisa dieksekusi
:: ============================================================
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -V >nul 2>nul
    if !errorlevel! equ 0 (
        set "PY_CMD=.venv\Scripts\python.exe"
        goto launch
    )
)

py -3 -V >nul 2>nul
if %errorlevel% equ 0 (
    set "PY_CMD=py -3"
    goto launch
)

python -V >nul 2>nul
if %errorlevel% equ 0 (
    set "PY_CMD=python"
    goto launch
)

:: Cek direktori instalasi Python per user jika PATH belum ter-refresh
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" -V >nul 2>nul
        if !errorlevel! equ 0 (
            set "PY_CMD=%%D\python.exe"
            goto launch
        )
    )
)

:: Cek direktori instalasi Python All Users
for /d %%D in ("C:\Program Files\Python*") do (
    if exist "%%D\python.exe" (
        "%%D\python.exe" -V >nul 2>nul
        if !errorlevel! equ 0 (
            set "PY_CMD=%%D\python.exe"
            goto launch
        )
    )
)

:: ============================================================
:: 2. Auto-Install Python jika belum terpasang
:: ============================================================
cls
echo ============================================================
echo                 AUTOMATION UPLOAD EVIDENCE
echo ============================================================
echo Python belum terdeteksi di laptop ini.
echo.
echo Sedang mengunduh dan memasang Python secara otomatis...
echo Mohon tunggu sebentar hingga proses selesai...
echo ============================================================
echo.

:: Opsi 1: Coba via winget
where winget >nul 2>nul
if %errorlevel% equ 0 (
    echo [1/2] Mencoba install Python via winget...
    winget install --id Python.Python.3.12 --exact --silent --accept-package-agreements --accept-source-agreements
    
    for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do (
        if exist "%%D\python.exe" (
            set "PY_CMD=%%D\python.exe"
            echo [2/2] Python berhasil dipasang!
            timeout /t 2 >nul
            goto launch
        )
    )
)

:: Opsi 2: Download installer resmi dari python.org via PowerShell
echo [1/2] Mengunduh installer resmi Python dari python.org...
set "PY_INSTALLER=%TEMP%\python_installer.exe"
powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; (New-Object Net.WebClient).DownloadFile('https://www.python.org/ftp/python/3.12.7/python-3.12.7-amd64.exe', '%PY_INSTALLER%')"

if not exist "%PY_INSTALLER%" (
    echo.
    echo [!] Gagal mengunduh installer otomatis.
    echo Silakan download dan install Python manual: https://www.python.org/downloads/
    echo (Pastikan centang 'Add python.exe to PATH' saat install).
    pause
    exit /b 1
)

echo [2/2] Memasang Python secara otomatis (silent install)...
start /wait "" "%PY_INSTALLER%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_pip=1

del /f /q "%PY_INSTALLER%" >nul 2>nul

for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python*") do (
    if exist "%%D\python.exe" (
        set "PY_CMD=%%D\python.exe"
        echo.
        echo ============================================================
        echo            PYTHON BERHASIL DIPASANG OTOMATIS!
        echo ============================================================
        timeout /t 2 >nul
        goto launch
    )
)

py -3 -V >nul 2>nul
if %errorlevel% equ 0 (
    set "PY_CMD=py -3"
    goto launch
)

python -V >nul 2>nul
if %errorlevel% equ 0 (
    set "PY_CMD=python"
    goto launch
)

echo.
echo ============================================================
echo Instalasi Python telah selesai!
echo Silakan TUTUP jendela ini dan BUKA KEMBALI file run.bat.
echo ============================================================
pause
exit /b 0

:: ============================================================
:: 3. Jalankan aplikasi
:: ============================================================
:launch
cls
%PY_CMD% "confluence_evidence.py" %*
if errorlevel 1 pause
