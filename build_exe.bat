@echo off
rem Builds dist\vpn.exe (terminal) and dist\VPNTool.exe (app) locally - a single file that needs no Python on the target laptop.
rem (Releases on GitHub are built automatically by .github\workflows\release.yml)
cd /d "%~dp0"
python -m pip install --disable-pip-version-check -q pyinstaller -r requirements.txt || goto :err
python -m PyInstaller --noconfirm --onefile --console --name vpn --uac-admin --icon docs\icon.ico ^
    --collect-all pywinauto --collect-all comtypes --collect-all keyring --hidden-import pystray._win32 ^
    vpn.py || goto :err
python -m PyInstaller --noconfirm --onefile --windowed --name VPNTool --uac-admin --icon docs\icon.ico ^
    --collect-all pywinauto --collect-all comtypes --collect-all keyring --hidden-import pystray._win32 ^
    vpn.py || goto :err
echo.
echo Done: %~dp0dist\vpn.exe and %~dp0dist\VPNTool.exe
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
