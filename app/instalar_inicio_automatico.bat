@echo off
rem Pede permissao de Administrador e instala a tarefa que inicia o monitor com o computador (usa a pasta onde este arquivo esta).
rem Para desinstalar: desinstalar_inicio_automatico.bat
net session >nul 2>&1
if errorlevel 1 (
  echo Pedindo permissao de Administrador...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar_tarefa.ps1"
echo.
pause
