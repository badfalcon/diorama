@echo off
chcp 65001 >nul
title Diorama
cd /d "%~dp0"
if not exist app.py goto nofiles

set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1 && goto found
set "PY=python"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 9))" >nul 2>&1 && goto found
goto nopython

:found
echo.
echo  必要な部品をそろえています。数分かかることがあります。
echo.
if not exist .venv\Scripts\python.exe %PY% -m venv .venv
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto failed
.venv\Scripts\python.exe app.py --shortcut
if errorlevel 1 goto failed
echo.
echo  準備ができました。デスクトップの「Diorama」をダブルクリックしてください。
echo.
pause
exit /b 0

:nofiles
echo.
echo  ZIP の中から直接開いています。先に ZIP を展開してから、もう一度開いてください。
echo.
pause
exit /b 1

:nopython
echo.
echo  Python 3.9 以上が見つかりません。
echo  https://www.python.org/downloads/ から入れて、もう一度 setup.bat を開いてください。
echo  入れるときは、最初の画面の「Add python.exe to PATH」にチェックを付けます。
echo.
pause
exit /b 1

:failed
echo.
echo  準備の途中で止まりました。上に出ている英語の文が原因です。
echo  ネットにつながっているか、Diorama を開いたままにしていないかを確かめて、もう一度開いてください。
echo.
pause
exit /b 1
