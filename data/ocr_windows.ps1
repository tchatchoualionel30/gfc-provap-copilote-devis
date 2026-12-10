param(
    [Parameter(Mandatory = $true)][string]$PdfPath,
    [Parameter(Mandatory = $true)][int]$PageIndex
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime

$null = [Windows.Data.Pdf.PdfDocument, Windows.Data.Pdf, ContentType = WindowsRuntime]
$null = [Windows.Data.Pdf.PdfPageRenderOptions, Windows.Data.Pdf, ContentType = WindowsRuntime]
$null = [Windows.Storage.Streams.InMemoryRandomAccessStream, Windows.Storage.Streams, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult, Windows.Foundation, ContentType = WindowsRuntime]

$asyncResultTask = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethodDefinition -and
        $_.GetParameters().Length -eq 1 -and $_.GetGenericArguments().Length -eq 1
    } | Select-Object -First 1
$asyncActionTask = [System.WindowsRuntimeSystemExtensions].GetMethods() |
    Where-Object {
        $_.Name -eq 'AsTask' -and -not $_.IsGenericMethodDefinition -and
        $_.GetParameters().Length -eq 1
    } | Select-Object -First 1

function Receive-WinRtResult($AsyncOperation, [type]$ResultType) {
    $task = $asyncResultTask.MakeGenericMethod($ResultType).Invoke($null, @($AsyncOperation))
    $task.Wait()
    $task.Result
}

$source = [System.IO.File]::OpenRead($PdfPath)
$pdfStream = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($source)
$pdf = Receive-WinRtResult ([Windows.Data.Pdf.PdfDocument]::LoadFromStreamAsync($pdfStream)) ([Windows.Data.Pdf.PdfDocument])
$ocr = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages()
if ($null -eq $ocr -or $PageIndex -lt 0 -or $PageIndex -ge $pdf.PageCount) { return }

$page = $pdf.GetPage([uint32]$PageIndex)
$stream = [Windows.Storage.Streams.InMemoryRandomAccessStream]::new()
$options = [Windows.Data.Pdf.PdfPageRenderOptions]::new()
$limit = [Math]::Min(2500, [Windows.Media.Ocr.OcrEngine]::MaxImageDimension)
$scale = $limit / [Math]::Max($page.Size.Width, $page.Size.Height)
$options.DestinationWidth = [uint32][Math]::Ceiling($page.Size.Width * $scale)
$options.DestinationHeight = [uint32][Math]::Ceiling($page.Size.Height * $scale)
try {
    $renderTask = $asyncActionTask.Invoke($null, @($page.RenderToStreamAsync($stream, $options)))
    $renderTask.Wait()
    $stream.Seek(0)
    $decoder = Receive-WinRtResult ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Receive-WinRtResult ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    try {
        $result = Receive-WinRtResult ($ocr.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        foreach ($line in $result.Lines) { [Console]::WriteLine($line.Text) }
    } finally {
        $bitmap.Dispose()
    }
} finally {
    $page.Dispose()
    $stream.Dispose()
    $pdfStream.Dispose()
    $source.Dispose()
}
