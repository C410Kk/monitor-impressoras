@echo off
rem Uso interno (chamado por iniciar.bat): acha o Python 3.10+ e define PYEXE e PYARGS.
rem Procura, nesta ordem: launcher "py", "python" do PATH (ignorando o atalho da Microsoft Store) e as pastas padrao de instalacao
rem (%LOCALAPPDATA%\Programs\Python, %ProgramFiles%\Python*, C:\Python*), mesmo que o Python nao esteja no PATH.
set "PYEXE="
set "PYARGS="
where py >nul 2>&1
if not errorlevel 1 (
  set "PYEXE=py"
  set "PYARGS=-3"
)
if not defined PYEXE (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    echo %%P | findstr /i "WindowsApps" >nul
    if errorlevel 1 if not defined PYEXE set "PYEXE=%%P"
  )
)
if not defined PYEXE (
  for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*" "%ProgramFiles%\Python3*" "C:\Python3*") do (
    if exist "%%~D\python.exe" set "PYEXE=%%~D\python.exe"
  )
)
if not defined PYEXE (
  echo Python 3.10 ou superior nao encontrado neste computador.
  echo Instale em https://www.python.org/downloads/  ^(marque "Add python.exe to PATH"^) e rode de novo.
  exit /b 1
)
"%PYEXE%" %PYARGS% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 (
  echo O Python encontrado ^("%PYEXE%"^) e anterior ao 3.10. Instale uma versao mais nova em https://www.python.org/downloads/
  exit /b 1
)
exit /b 0
