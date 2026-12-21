param(
    [string]$InputPdf = "",
    [string]$OutputJson = "",
    [switch]$NoExplorer,
    [switch]$Studio
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8

$ProjectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $ProjectRoot

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Сметчик v1.2.0 — разбор рабочей документации (PDF -> JSON)" -ForegroundColor Cyan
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
    & $VenvPy -c "import pypdfium2, pypdf, cv2, numpy, rapidocr, onnxruntime, PIL" *> $null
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

# 2. Автопроверка локальных моделей (7 рабочих файлов + SHA-256)
$ExpectedModels = [ordered]@{
    "ch_PP-OCRv5_det_mobile.onnx"          = "4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae"
    "eslav_PP-OCRv5_rec_mobile.onnx"       = "08705d6721849b1347d26187f15a5e362c431963a2a62bfff4feac578c489aab"
    "ppocrv5_eslav_dict.txt"               = "3e95f1581557162870cacdba5af91a4c6be2890710d395b0c3c7578e7ee5e6eb"
    "ch_ppocr_mobile_v2.0_cls_mobile.onnx" = "e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c"
    "cyr_PP-OCRv6_small_rec.onnx"          = "2a65cb1e61be839195045783d6d85413374232cbaa7c9713a0c163c0ebf76e53"
    "ppocrv6_cyr_dict.txt"                 = "db40aa52ceb112055be80c694afdf655d5d2c4f7873704524cc16a447ca913ba"
    "PP-LCNet_x1_0_doc_ori.onnx"           = "af9a0a4f317ff0709ce752067807f819cb15d883f8ecad89f28df1c6ee2d9c92"
}
$ModelsDir = Join-Path $ProjectRoot "models"
$BadModels = @()
foreach ($entry in $ExpectedModels.GetEnumerator()) {
    $mp = Join-Path $ModelsDir $entry.Key
    if (-not (Test-Path -LiteralPath $mp)) {
        $BadModels += $entry.Key
    } else {
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $mp).Hash.ToLowerInvariant()
        if ($hash -ne $entry.Value) {
            $BadModels += $entry.Key
        }
    }
}
if ($BadModels.Count -gt 0) {
    Write-Host "[2/3] Не хватает или повреждены локальные модели ($($BadModels.Count)) — скачиваю и проверяю SHA-256..." -ForegroundColor Yellow
    & $VenvPy (Join-Path $ProjectRoot "scripts\download_models.py")
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ОШИБКА: не удалось скачать модели. Проверьте интернет и повторите запуск." -ForegroundColor Red
        exit $LASTEXITCODE
    }
}

if ($Studio) {
    Write-Host "[3/3] Запуск Smetchik Studio..." -ForegroundColor Cyan
    & $VenvPy -X utf8 (Join-Path $ProjectRoot "scripts\studio_app.py")
    exit $LASTEXITCODE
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
