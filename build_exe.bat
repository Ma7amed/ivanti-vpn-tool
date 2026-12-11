@echo off
rem Builds dist\vpn.exe locally - a single file that needs no Python on the target laptop.
rem (Releases on GitHub are built automatically by .github\workflows\release.yml)
cd /d "%~dp0"
python -m pip install --disable-pip-version-check -q pyinstaller -r requirements.txt || goto :err
rem generate the UI Automation helper now, so it is packed into vpn.exe (faster start)
python -c "from pywinauto.uia_defines import IUIA; IUIA(); import comtypes.gen.UIAutomationClient" || goto :err
python -m PyInstaller --noconfirm --onefile --console --hide-console hide-early --name vpn --uac-admin --icon docs\icon.ico ^
    --collect-all pywinauto --collect-all comtypes --collect-all keyring ^
    --hidden-import comtypes.gen.UIAutomationClient ^
    vpn.py || goto :err
echo.
echo Done: %~dp0dist\vpn.exe
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
