@echo off
pushd "%~dp0"
echo ==============================================================================
echo   BACKUP E SINCRONIZACAO GITHUB - GRADE ESPORTIVA
echo ==============================================================================
git status
git add .
git commit -m "chore: atualizacao GradeEsportiva"
git push origin main
popd
pause
