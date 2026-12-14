@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo 先に run.bat を一度実行して、仮想環境と必要なライブラリを準備してください。
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m unittest discover -s tests -v
set RESULT=%ERRORLEVEL%
echo.
if "%RESULT%"=="0" (
    echo テストはすべて成功しました。
) else (
    echo テストに失敗しました。上の結果を確認してください。
)
pause
exit /b %RESULT%
