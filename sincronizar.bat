@echo off
setlocal
echo Se comprueban los perifericos de Windows antes de conectar con la Raspberry Pi.
echo Si falla SSH o el motor remoto no arranca, se usa el motor de Windows con los mismos perifericos.
"%~dp0.venv\Scripts\python.exe" "%~dp0run.py" sync %*
set "resultado=%errorlevel%"
if not "%resultado%"=="0" pause
exit /b %resultado%
