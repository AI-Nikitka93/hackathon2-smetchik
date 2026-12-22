@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -X utf8 -c "import pypdfium2, pypdf, cv2, numpy, rapidocr, onnxruntime, PIL" >nul 2>nul
  if not errorlevel 1 (
    if exist "models\ch_PP-OCRv5_det_mobile.onnx" if exist "models\eslav_PP-OCRv5_rec_mobile.onnx" if exist "models\ppocrv5_eslav_dict.txt" if exist "models\ch_ppocr_mobile_v2.0_cls_mobile.onnx" if exist "models\cyr_PP-OCRv6_small_rec.onnx" if exist "models\ppocrv6_cyr_dict.txt" if exist "models\PP-LCNet_x1_0_doc_ori.onnx" (
      ".venv\Scripts\python.exe" -X utf8 "scripts\studio_app.py" %*
      set "RC=%errorlevel%"
      if not "%RC%"=="0" if "%NO_PAUSE%"=="" pause
      exit /b %RC%
    )
  )
)
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -File "%~dp0scripts\gui_launcher.ps1" -Studio %*
set "RC=%errorlevel%"
if not "%RC%"=="0" if "%NO_PAUSE%"=="" pause
exit /b %RC%
