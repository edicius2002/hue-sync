@echo off
setlocal
"%~dp0.venv\Scripts\python.exe" "%~dp0run.py" sync %*
set "resultado=%errorlevel%"
if not "%resultado%"=="0" pause
exit /b %resultado%
