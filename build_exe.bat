@echo off
rem Builds dist\vpn.exe locally - a single file that needs no Python on the target laptop.
rem (Releases on GitHub are built automatically by .github\workflows\release.yml)
rem Needs gcc (MinGW-w64) for the tiny Win+R launcher: winget install BrechtSanders.WinLibs.POSIX.UCRT
cd /d "%~dp0"
python -m pip install --disable-pip-version-check -q "pyinstaller>=6" -r requirements.txt || goto :err
rem generate the UI Automation helper now, so it is packed into vpn.exe (faster start)
python -c "from pywinauto.uia_defines import IUIA; IUIA(); import comtypes.gen.UIAutomationClient" || goto :err
pushd launcher
windres vpnlauncher.rc -O coff -o res.o || (popd & goto :err)
gcc -O2 -s -municode -mwindows -o ..\vpnlauncher.exe vpnlauncher.c res.o -lshell32 || (popd & goto :err)
popd
python -m PyInstaller --noconfirm --onefile --console --name vpn --uac-admin --icon docs\icon.ico ^
    --collect-all pywinauto --collect-all comtypes --collect-all keyring ^
    --hidden-import comtypes.gen.UIAutomationClient ^
    --add-binary "vpnlauncher.exe;." --add-data "vpn.py;." ^
    vpn.py || goto :err
echo.
echo Done: %~dp0dist\vpn.exe
pause
exit /b 0
:err
echo Build failed.
pause
exit /b 1
