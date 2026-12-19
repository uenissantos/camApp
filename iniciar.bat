@echo off
setlocal
cd /d "%~dp0"
title Cameras

rem --- acha o Python (py launcher ou python) ---
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY (
    where python >nul 2>nul && set "PY=python"
)
if not defined PY (
    echo Python nao encontrado. Instale em https://www.python.org/downloads/
    echo e marque "Add Python to PATH" na instalacao.
    pause
    exit /b 1
)

rem --- cria o ambiente virtual na primeira vez ---
if not exist ".venv\Scripts\python.exe" (
    echo Criando ambiente virtual...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo Falha ao criar o ambiente virtual.
        pause
        exit /b 1
    )
)

rem --- instala dependencias so se faltar alguma ---
".venv\Scripts\python.exe" -c "import PySide6, av, numpy, keyring, cv2" >nul 2>nul
if errorlevel 1 (
    echo Instalando dependencias ^(primeira vez, pode demorar^)...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip -q
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Falha ao instalar as dependencias.
        pause
        exit /b 1
    )
)

rem --- inicia o app (argumentos do .bat sao repassados: iniciar.bat --host 192.168.1.2) ---
".venv\Scripts\python.exe" main.py %*
if errorlevel 1 (
    echo.
    echo O app fechou com erro.
    pause
)
endlocal
