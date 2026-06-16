@echo off
REM Talos LIVE launcher
cd /d "%~dp0"
if "%ANTHROPIC_API_KEY%"=="" set /p "ANTHROPIC_API_KEY=Enter ANTHROPIC_API_KEY: "
echo.
echo [Talos LIVE] open Chrome: http://localhost:8200
echo.
"C:\Users\cha97\anaconda3\envs\test\python.exe" -m uvicorn talos_server:app --port 8200 --reload
