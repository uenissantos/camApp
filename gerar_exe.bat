@echo off
setlocal
cd /d "%~dp0"
title Gerar Cameras.exe

rem --- acha o Python ---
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

rem --- ambiente virtual ---
if not exist ".venv\Scripts\python.exe" (
    echo Criando ambiente virtual...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo Falha ao criar o ambiente virtual.
        pause
        exit /b 1
    )
)

echo Instalando dependencias e o PyInstaller ^(pode demorar^)...
".venv\Scripts\python.exe" -m pip install --upgrade pip -q
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller pillow
if errorlevel 1 (
    echo Falha ao instalar as dependencias.
    pause
    exit /b 1
)

if not exist "icone.ico" ".venv\Scripts\python.exe" tools\gerar_icone.py
if not exist "models\yolox_nano.onnx" (
    echo Baixando o modelo de deteccao de pessoa ^(YOLOX-Nano, Apache-2.0^)...
    powershell -NoProfile -Command "Invoke-WebRequest -Uri 'https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx' -OutFile 'models\yolox_nano.onnx'"
)

echo.
echo Gerando o executavel unico, aguarde...
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --onefile --windowed ^
    --name "Cameras" ^
    --icon "icone.ico" ^
    --add-data "models;models" ^
    --add-data "icone.ico;." ^
    --hidden-import keyring.backends.Windows ^
    --collect-submodules keyring ^
    main.py
if errorlevel 1 (
    echo.
    echo Falha ao gerar o executavel.
    pause
    exit /b 1
)

echo.
echo ============================================
echo  Pronto: dist\Cameras.exe
echo  Um arquivo so, pode copiar para onde quiser.
echo ============================================
pause
endlocal
