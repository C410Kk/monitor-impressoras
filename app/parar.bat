@echo off
rem Para o monitor de impressoras que estiver ouvindo na porta 8110 (ajuste o numero se usou outra porta).
powershell -NoProfile -Command "$c = Get-NetTCPConnection -LocalPort 8110 -State Listen -ErrorAction SilentlyContinue; if ($c) { $c | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }; 'Monitor parado.' } else { 'Nao ha monitor rodando na porta 8110.' }"
pause
