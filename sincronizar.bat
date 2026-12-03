@echo off
setlocal
rem El lanzador intenta SSH con la Raspberry y usa el motor de Windows si falla.
"%~dp0.venv\Scripts\python.exe" "%~dp0run.py" sync %*
set "resultado=%errorlevel%"
if not "%resultado%"=="0" pause
exit /b %resultado%
