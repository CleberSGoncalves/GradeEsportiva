@echo off
pushd "%~dp0"
title 3. Instalar Servico Windows 24x7 - Grade Esportiva
echo ==============================================================================
echo   PASSO 3: INSTALACAO DO SERVICO WINDOWS 24x7 E WATCHDOG (Porta 8095)
echo ==============================================================================
echo.
python app\service_manager.py install
echo.
echo Iniciando servico em segundo plano silencioso...
python app\service_manager.py start
echo.
python app\service_manager.py status
echo.
echo ==============================================================================
echo Pronto! Acesse no navegador: http://localhost:8095
echo ==============================================================================
popd
pause
