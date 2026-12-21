param(
    [string]$InputPdf = "",
    [string]$OutputJson = "",
    [switch]$NoExplorer
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $ProjectRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Сметчик v1.0.0 — разбор рабочей документации (PDF -> JSON)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

# 1. Автоподготовка .venv (если запускаете впервые или установка ранее оборвалась)
$VenvPy = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $VenvPy)) {
    Write-Host "[1/3] Первый запуск: создаю окружение .venv..." -ForegroundColor Yellow
    $CreatedVenv = $false
    if (Get-Command python -ErrorAction SilentlyContinue) {
        try {
            & python --version *> $null
            if ($LASTEXITCODE -eq 0) {
                & python -m venv (Join-Path $ProjectRoot ".venv")
                $CreatedVenv = ($LASTEXITCODE -eq 0)
            }
        } catch {
            $CreatedVenv = $false
        }
    }
    if (-not $CreatedVenv -and (Get-Command py -ErrorAction SilentlyContinue)) {
        & py -3 -m venv (Join-Path $ProjectRoot ".venv")
        $CreatedVenv = ($LASTEXITCODE -eq 0)
    }
    if (-not $CreatedVenv) {
        Write-Host "ОШИБКА: Python 3.10+ не найден или не удалось создать .venv." -ForegroundColor Red
        Write-Host "Установите Python с https://www.python.org/downloads/ (отметьте Add python.exe to PATH)." -ForegroundColor Red
        exit 1
    }
}

$DepsOk = $false
try {
    & $VenvPy -c "import pymupdf, cv2, numpy, scipy, rapidocr, onnxruntime, PIL" *> $null
    $DepsOk = ($LASTEXITCODE -eq 0)
} catch {
    $DepsOk = $false
}
if (-not $DepsOk) {
    $ReqFile = Join-Path $ProjectRoot "requirements.lock"
    if (-not (Test-Path -LiteralPath $ReqFile)) {
        $ReqFile = Join-Path $ProjectRoot "requirements.txt"
    }
    Write-Host "[1/3] Устанавливаю библиотеки из $(Split-Path -Leaf $ReqFile) (один раз, нужен интернет)..." -ForegroundColor Yellow
    & $VenvPy -m pip install -r $ReqFile
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ОШИБКА: не удалось установить библиотеки (код $LASTEXITCODE)." -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

# 2. Автопроверка локальных моделей (6 рабочих файлов)
$RequiredModels = @(
    "ch_PP-OCRv5_det_mobile.onnx",
    "eslav_PP-OCRv5_rec_mobile.onnx",
    "ppocrv5_eslav_dict.txt",
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx",
    "cyr_PP-OCRv6_small_rec.onnx",
    "ppocrv6_cyr_dict.txt"
)
$ModelsDir = Join-Path $ProjectRoot "models"
$MissingModels = @($RequiredModels | Where-Object { -not (Test-Path -LiteralPath (Join-Path $ModelsDir $_)) })
if ($MissingModels.Count -gt 0) {
    Write-Host "[2/3] Не хватает локальных моделей ($($MissingModels.Count)) — скачиваю один раз (нужен интернет)..." -ForegroundColor Yellow
    & $VenvPy (Join-Path $ProjectRoot "scripts\download_models.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ОШИБКА: не удалось скачать модели. Проверьте интернет и повторите запуск." -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

# 3. Выбор PDF-файла через обычное окно Windows
if ([string]::IsNullOrWhiteSpace($InputPdf)) {
    Add-Type -AssemblyName System.Windows.Forms
    $dlg = New-Object System.Windows.Forms.OpenFileDialog
    $dlg.Title = "Выберите PDF или изображение рабочей документации"
    $dlg.Filter = "PDF и изображения (*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff)|*.pdf;*.png;*.jpg;*.jpeg;*.webp;*.bmp;*.tif;*.tiff|PDF файлы (*.pdf)|*.pdf|Все файлы (*.*)|*.*"
    $dlg.InitialDirectory = $ProjectRoot
    $dlg.Multiselect = $false
    $res = $dlg.ShowDialog()
    if ($res -ne [System.Windows.Forms.DialogResult]::OK) {
        Write-Host "Выбор файла отменён." -ForegroundColor Yellow
        exit 0
    }
    $InputPdf = $dlg.FileName
}

if (-not (Test-Path -LiteralPath $InputPdf -PathType Leaf)) {
    Write-Host "ОШИБКА: PDF-файл не найден: $InputPdf" -ForegroundColor Red
    exit 1
}

$InputPdfFull = (Resolve-Path -LiteralPath $InputPdf).Path
if ([string]::IsNullOrWhiteSpace($OutputJson)) {
    $PdfDir = Split-Path -Parent $InputPdfFull
    $PdfStem = [System.IO.Path]::GetFileNameWithoutExtension($InputPdfFull)
    $OutputJson = Join-Path $PdfDir "$($PdfStem)_answer.json"
} elseif (-not [System.IO.Path]::IsPathRooted($OutputJson)) {
    $OutputJson = [System.IO.Path]::GetFullPath((Join-Path (Get-Location).Path $OutputJson))
} else {
    $OutputJson = [System.IO.Path]::GetFullPath($OutputJson)
}

Write-Host ""
Write-Host "Входной PDF:   $InputPdfFull"
Write-Host "Выходной JSON: $OutputJson"
Write-Host ""
Write-Host "Обработка запущена (работает 100% офлайн, обычно 35-60 сек для 9 страниц)..." -ForegroundColor Cyan

$sw = [System.Diagnostics.Stopwatch]::StartNew()
& $VenvPy -X utf8 (Join-Path $ProjectRoot "solve.py") $InputPdfFull $OutputJson -v
$rc = $LASTEXITCODE
$sw.Stop()

Write-Host ""
if ($rc -ne 0) {
    Write-Host "ОШИБКА обработки (код $rc). Проверьте сообщения выше." -ForegroundColor Red
    exit $rc
}

$elapsedSec = [math]::Round($sw.Elapsed.TotalSeconds, 1)
try {
    $data = Get-Content -LiteralPath $OutputJson -Raw -Encoding UTF8 | ConvertFrom-Json
    $matCount = @($data.materials).Count
    $wrkCount = @($data.works).Count
    Write-Host "============================================================" -ForegroundColor Green
    Write-Host "  ГОТОВО!" -ForegroundColor Green
    Write-Host "  Файл сохранён: $OutputJson" -ForegroundColor Green
    Write-Host "  Материалов: $matCount | Работ: $wrkCount | Время: $elapsedSec сек" -ForegroundColor Green
    Write-Host "============================================================" -ForegroundColor Green
} catch {
    Write-Host "ГОТОВО! Файл сохранён: $OutputJson (время: $elapsedSec сек)" -ForegroundColor Green
}

if (-not $NoExplorer -and [string]::IsNullOrEmpty($env:NO_PAUSE)) {
    Start-Process -FilePath "explorer.exe" -ArgumentList "/select,`"$OutputJson`""
}
exit 0
