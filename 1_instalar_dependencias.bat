@echo off
pushd "%~dp0"
title 1. Instalar Dependencias Python e Playwright - Grade Esportiva
echo ==============================================================================
echo   PASSO 1: INSTALACAO DE DEPENDENCIAS PYTHON E CHROMIUM (GradeEsportiva)
echo ==============================================================================
echo.
python --version >nul 2>&1
if %errorlevel% neq 0 (
    echo [ERRO CRITICO] Python 3.10+ nao encontrado no PATH do Windows!
    echo Instale o Python marcando "Add Python to PATH".
    popd
    pause
    exit /b 1
)

echo Instalando bibliotecas Python...
python -m pip install --upgrade pip
python -m pip install -r requirements.txt --trusted-host pypi.org --trusted-host files.pythonhosted.org
echo.
echo Instalando navegador Chromium Headless do Playwright...
python -m playwright install chromium
echo.
echo ==============================================================================
echo [OK] Dependencias da Central de Grade Esportiva instaladas com sucesso!
echo ==============================================================================
popd
pause
