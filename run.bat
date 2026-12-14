@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Pythonの仮想環境を作成しています...
    py -3 -m venv .venv
    if errorlevel 1 goto :error
)

echo 必要なライブラリを確認しています...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo.
echo 家計簿アプリを起動します。
echo ブラウザーで http://127.0.0.1:5000 を開いてください。
echo 終了するときは、この画面で Ctrl+C を押してください。
echo.
".venv\Scripts\python.exe" kakeibo.py
pause
exit /b 0

:error
echo.
echo 起動に失敗しました。Python 3.10以上とインターネット接続を確認してください。
pause
exit /b 1
