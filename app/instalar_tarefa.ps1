# Registra (ou remove) uma tarefa do Windows que inicia o monitor de impressoras com o computador, a partir DESTA pasta.
# EXECUÇÃO: como Administrador:  powershell -ExecutionPolicy Bypass -File instalar_tarefa.ps1 [-Remover] [-Porta 8110]
# O QUE FAZ: cria a tarefa "MonitorImpressoras" (inicia no boot, como SYSTEM, reinicia se falhar) apontando para o Python e para esta pasta, e já a inicia.
#            Se mover a pasta depois, rode de novo este script. -Remover apaga a tarefa e para o monitor. Não altera nada nas impressoras.
param([switch]$Remover, [int]$Porta = 8110)
$ErrorActionPreference = "Stop"
$nome = "MonitorImpressoras"
$pasta = Split-Path -Parent $MyInvocation.MyCommand.Path
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) { Write-Host "Rode como Administrador (botao direito no PowerShell > Executar como administrador)." -ForegroundColor Red; exit 1 }

if ($Remover) {
    Stop-ScheduledTask -TaskName $nome -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $nome -Confirm:$false -ErrorAction SilentlyContinue
    Get-NetTCPConnection -LocalPort $Porta -State Listen -ErrorAction SilentlyContinue | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }
    Write-Host "Tarefa '$nome' removida e monitor parado."
    exit 0
}

$py = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $py -or $py -like "*WindowsApps*") {   # fora do PATH: procura nas pastas padrao de instalacao (a mais nova primeiro)
    $py = @("$env:LOCALAPPDATA\Programs\Python\Python3*", "$env:ProgramFiles\Python3*", "C:\Python3*") | ForEach-Object { Get-ChildItem $_ -Directory -ErrorAction SilentlyContinue } | Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName "python.exe" } | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $py -or $py -like "*WindowsApps*") { Write-Host "Python nao encontrado no PATH (ou so o atalho da loja). Instale em python.org com 'Add python.exe to PATH'." -ForegroundColor Red; exit 1 }

$acao = New-ScheduledTaskAction -Execute $py -Argument "monitor.py --porta $Porta" -WorkingDirectory $pasta
$gatilho = New-ScheduledTaskTrigger -AtStartup
$cfg = New-ScheduledTaskSettingsSet -RestartCount 5 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable
Register-ScheduledTask -TaskName $nome -Action $acao -Trigger $gatilho -Settings $cfg -User "SYSTEM" -RunLevel Highest -Description "Monitor de impressoras (SNMP, somente leitura) - painel em http://localhost:$Porta" -Force | Out-Null
Start-ScheduledTask -TaskName $nome
Write-Host "Tarefa '$nome' criada e iniciada. Painel: http://localhost:$Porta  (pasta: $pasta)"
