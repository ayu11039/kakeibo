@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv-build\Scripts\python.exe" (
    echo Windowsアプリのビルド環境を作成しています...
    py -3 -m venv .venv-build
    if errorlevel 1 goto :error
)

".venv-build\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv-build\Scripts\python.exe" -m pip install -r requirements-desktop.txt
if errorlevel 1 goto :error
".venv-build\Scripts\python.exe" -m PyInstaller --noconfirm --clean Kakeibo.spec
if errorlevel 1 goto :error

if not exist "dist\Kakeibo" goto :error
copy /Y "README-WINDOWS.txt" "dist\Kakeibo\README-WINDOWS.txt" >nul

echo.
echo ビルド完了: dist\Kakeibo\Kakeibo.exe
echo EXEと_internalフォルダーを一緒に移動してください。
start "" "dist\Kakeibo\Kakeibo.exe"
pause
exit /b 0

:error
echo.
echo ビルドに失敗しました。上のエラーを確認してください。
pause
exit /b 1
