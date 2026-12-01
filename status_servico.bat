@echo off
pushd "%~dp0"
python app\service_manager.py status
popd
pause
