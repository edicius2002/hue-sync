@echo off
setlocal
echo Primero se intenta iniciar el motor en la Raspberry Pi por SSH.
echo Si falla el enlace o el motor remoto no arranca, el motor se inicia en Windows sin pedirte nada.
"%~dp0.venv\Scripts\python.exe" "%~dp0run.py" sync %*
set "resultado=%errorlevel%"
if not "%resultado%"=="0" pause
exit /b %resultado%
