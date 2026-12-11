@echo off
rem Builds dist\vpn.exe locally - a single file that needs no Python on the target laptop.
rem (Releases on GitHub are built automatically by .github\workflows\release.yml)
cd /d "%~dp0"
python -m pip install --disable-pip-version-check -q pyinstaller -r requirements.txt || goto :err
python -m PyInstaller --noconfirm --onefile --console --name vpn --uac-admin --icon docs\icon.ico ^
    --collect-all pywinauto --collect-all comtypes --collect-all keyring ^
    vpn.py || goto :err
echo.
echo Done: %~dp0dist\vpn.exe
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
