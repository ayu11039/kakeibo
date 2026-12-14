@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
    echo Python 3 が見つかりません。Python 3.10 以上をインストールしてください。
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo VS Code用の仮想環境を作成しています...
    py -3 -m venv .venv
    if errorlevel 1 goto :error
)

".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

echo.
echo 開発環境の準備が完了しました。
echo VS Codeでこのフォルダーを開き、.venv をPythonインタープリターに選択してください。
echo 実行: .venv\Scripts\python.exe kakeibo.py
pause
exit /b 0

:error
echo 開発環境の準備に失敗しました。
pause
exit /b 1
