@echo off
setlocal EnableExtensions DisableDelayedExpansion
title Transport Measurement - Local Only

:: Frozen pre-update source, including the original local magnetic-control edits.
:: Source, Python runtime, settings and temporary files stay on drive D.
for %%I in ("%~dp0..\Transport_Pyside6_LocalOnly_20261112") do set "TRANSPORT_LOCAL_ONLY_ROOT=%%~fI"
set "TRANSPORT_LOCAL_ONLY_PYTHON=%TRANSPORT_LOCAL_ONLY_ROOT%\.venv\Scripts\python.exe"
set "TRANSPORT_LOCAL_ONLY_PYTHONW=%TRANSPORT_LOCAL_ONLY_ROOT%\.venv\Scripts\pythonw.exe"
if not exist "%TRANSPORT_LOCAL_ONLY_ROOT%\transport_UI.py" goto missing
if not exist "%TRANSPORT_LOCAL_ONLY_PYTHON%" goto missing
if not exist "%TRANSPORT_LOCAL_ONLY_PYTHONW%" goto missing

set "SPECTRALSWEEP_CONFIG_PATH=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\config.json"
set "TRANSPORT_LOCAL_ONLY_SETTINGS=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\TransportUI.ini"
set "APPDATA=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\Roaming"
set "LOCALAPPDATA=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\Local"
set "TEMP=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\tmp"
set "TMP=%TEMP%"
set "MPLCONFIGDIR=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\matplotlib"
set "QML_DISK_CACHE_PATH=%TRANSPORT_LOCAL_ONLY_ROOT%\local-profile\qml-cache"
set "PYTHONNOUSERSITE=1"
set "PYTHONHOME="
set "PYTHONPATH="
for %%D in ("%APPDATA%" "%LOCALAPPDATA%" "%TEMP%" "%MPLCONFIGDIR%" "%QML_DISK_CACHE_PATH%") do if not exist "%%~D" mkdir "%%~D"
cd /d "%TRANSPORT_LOCAL_ONLY_ROOT%"

set "TRANSPORT_LOCAL_ONLY_FRONTEND=quick"
set "TRANSPORT_LOCAL_ONLY_ARGS="
if /I "%~1"=="--widgets" (
    set "TRANSPORT_LOCAL_ONLY_FRONTEND=widgets"
    set "TRANSPORT_LOCAL_ONLY_ARGS=--widgets"
)
echo Starting the preserved Local Only version from:
echo %TRANSPORT_LOCAL_ONLY_ROOT%
"%TRANSPORT_LOCAL_ONLY_PYTHON%" -B tools\check_transport_startup.py --dependencies-only
if errorlevel 1 goto failed
"%TRANSPORT_LOCAL_ONLY_PYTHON%" -B tools\check_transport_startup.py --frontend %TRANSPORT_LOCAL_ONLY_FRONTEND%
if errorlevel 1 goto failed
if /I "%~1"=="--check" exit /b 0
start "Transport Measurement - Local Only" "%TRANSPORT_LOCAL_ONLY_PYTHONW%" -B "%TRANSPORT_LOCAL_ONLY_ROOT%\transport_UI.py" %TRANSPORT_LOCAL_ONLY_ARGS%
exit /b 0

:missing
echo [ERROR] The preserved Local Only source or Python environment is missing.
echo Expected folder: %TRANSPORT_LOCAL_ONLY_ROOT%
goto failed

:failed
echo [ERROR] Local Only startup failed. No Git update or dependency download was attempted.
if /I not "%~1"=="--check" pause
exit /b 1
