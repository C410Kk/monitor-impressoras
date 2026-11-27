@echo off
rem Abre o monitor em modo quiosque (tela cheia, sem barra de endereco) para deixar na TV/monitor.
rem Se o monitor ainda nao estiver rodando, inicia o monitor.py minimizado e espera responder.
rem Para sair do modo kiosk do Edge: Alt+F4. O monitor continua rodando em segundo plano.
setlocal
cd /d "%~dp0"
set "URL=http://localhost:8110/?quiosque=1"

call :check
if not errorlevel 1 goto abrir

echo Monitor nao encontrado em http://localhost:8110. Iniciando...
call "%~dp0_achar_python.bat"
if errorlevel 1 (
  pause
  exit /b 1
)
start "Monitor de Impressoras" /min "%PYEXE%" %PYARGS% monitor.py
call :esperar
if errorlevel 1 (
  echo.
  echo O monitor nao respondeu em http://localhost:8110.
  echo Rode iniciar.bat em outra janela para ver a mensagem de erro.
  pause
  exit /b 1
)

:abrir
set "EDGE="
for %%E in ("%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" "%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe") do (
  if not defined EDGE if exist "%%~E" set "EDGE=%%~E"
)
if not defined EDGE (
  echo Microsoft Edge nao encontrado neste computador.
  echo Abra o navegador manualmente em: %URL%
  echo No navegador, pressione F11 e clique no botao "Quiosque".
  pause
  exit /b 1
)
start "" "%EDGE%" --kiosk "%URL%" --no-first-run --no-default-browser-check
exit /b 0

:check
powershell -NoProfile -Command "try{$r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8110/';if($r.StatusCode -eq 200){exit 0}else{exit 1}}catch{exit 1}"
exit /b

:esperar
rem Espera ate 60 s o servidor responder. Usa PowerShell em vez de timeout/ping
rem para funcionar tambem quando a entrada do .bat esta redirecionada.
powershell -NoProfile -Command "$fim=(Get-Date).AddSeconds(60);while((Get-Date) -lt $fim){try{$r=Invoke-WebRequest -UseBasicParsing -TimeoutSec 2 'http://127.0.0.1:8110/';if($r.StatusCode -eq 200){exit 0}}catch{};Start-Sleep -Seconds 1};exit 1"
exit /b
