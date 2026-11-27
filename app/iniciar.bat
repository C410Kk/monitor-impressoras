@echo off
rem Inicia o monitor de impressoras e abre o painel no navegador. Roda de QUALQUER pasta (use a pasta onde extraiu o pacote).
rem IMPORTANTE: extraia o zip antes (botao direito > Extrair tudo); nao rode de dentro do zip.
rem Para parar: feche esta janela ou use parar.bat. Para deixar sempre ligado: instalar_inicio_automatico.bat.
setlocal
cd /d "%~dp0"
call "%~dp0_achar_python.bat"
if errorlevel 1 (
  pause
  exit /b 1
)
echo Python encontrado: %PYEXE% %PYARGS%
echo Monitor de impressoras: coleta a cada 60 s. Painel em http://localhost:8110  ^(esta janela precisa ficar aberta^)
"%PYEXE%" %PYARGS% monitor.py --abrir
if errorlevel 1 (
  echo.
  echo O monitor terminou com erro. Se a mensagem acima fala de porta em uso, ja existe um monitor rodando: use parar.bat e tente de novo.
  pause
)
