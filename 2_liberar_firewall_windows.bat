@echo off
pushd "%~dp0"
title 2. Liberar Firewall Windows Porta 8095 - Grade Esportiva
echo ==============================================================================
echo   PASSO 2: LIBERACAO DE PORTA NO FIREWALL DO WINDOWS (PORTA TCP 8095)
echo ==============================================================================
echo.
echo Configurando regra de entrada TCP 8095 (sem conflito com Monitor_Servicos 8092)...
netsh advfirewall firewall delete rule name="GradeEsportiva_Dashboard_8095" protocol=TCP localport=8095 >nul 2>&1
netsh advfirewall firewall add rule name="GradeEsportiva_Dashboard_8095" dir=in action=allow protocol=TCP localport=8095 profile=any
echo.
echo [OK] Porta TCP 8095 liberada no Firewall do Windows!
echo ==============================================================================
popd
pause
