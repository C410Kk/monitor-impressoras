@echo off
rem Remove a tarefa MonitorImpressoras e para o monitor.
net session >nul 2>&1
if errorlevel 1 (
  echo Pedindo permissao de Administrador...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar_tarefa.ps1" -Remover
echo.
pause
