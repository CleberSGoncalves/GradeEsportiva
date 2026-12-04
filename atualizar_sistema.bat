@echo off
pushd "%~dp0"
title Atualizador Automatico - Central de Grade Esportiva
echo ==============================================================================
echo     ATUALIZADOR AUTOMATICO - CENTRAL DE GRADE ESPORTIVA (Porta 8095)
echo ==============================================================================
echo.
echo 1. Verificando dependencias Python...
python -m pip install -r requirements.txt --trusted-host pypi.org --trusted-host files.pythonhosted.org --no-warn-script-location >nul 2>&1
echo [OK] Dependencias conferidas.
echo.
echo 2. Buscando e aplicando atualizacoes do GitHub (kimsuportecaptacao/GradeEsportiva)...
python -c "from app.updater import apply_update; res = apply_update(); print(res.get('message') or res.get('error') or res)"
echo.
echo 3. Reiniciando o servico Windows para carregar a nova versao...
python app\service_manager.py restart
echo.
echo 4. Status atual do servico:
python app\service_manager.py status
echo.
echo ==============================================================================
echo Concluido! Acesse http://localhost:8095
echo ==============================================================================
popd
pause
