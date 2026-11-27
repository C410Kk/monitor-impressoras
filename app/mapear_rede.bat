@echo off
rem Varre uma faixa de IPs por SNMP (somente leitura) e cadastra as impressoras novas em impressoras.json.
rem Rode so em faixas que o TI autoriza. Exemplo de faixa: 10.0.0.0/24
setlocal
cd /d "%~dp0"
call "%~dp0_achar_python.bat"
if errorlevel 1 (
  pause
  exit /b 1
)
"%PYEXE%" %PYARGS% mapear.py %*
echo.
pause
