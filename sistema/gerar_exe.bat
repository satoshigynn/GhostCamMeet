@echo off
rem Gera de novo o GhostCamMeet.exe a partir de sistema\painel.py.
rem Precisa de Python com os pacotes pyinstaller e pillow. Feche o GhostCamMeet antes.
setlocal
set "SIS=%~dp0"
set "OBRA=%TEMP%\ghostcammeet_build"

python "%SIS%icone.py" || goto :erro
python -m PyInstaller --noconfirm --clean --log-level ERROR --onefile --windowed ^
  --name "GhostCamMeet" --icon "%SIS%ghostcam.ico" --add-data "%SIS%ghostcam.ico;." ^
  --exclude-module imageio_ffmpeg --exclude-module numpy --exclude-module cv2 ^
  --distpath "%OBRA%\dist" --workpath "%OBRA%\build" --specpath "%OBRA%" "%SIS%painel.py" || goto :erro
copy /y "%OBRA%\dist\GhostCamMeet.exe" "%SIS%..\GhostCamMeet.exe" >nul || goto :erro
echo Pronto: GhostCamMeet.exe atualizado.
exit /b 0

:erro
echo Falhou. Feche o GhostCamMeet e tente de novo.
exit /b 1
