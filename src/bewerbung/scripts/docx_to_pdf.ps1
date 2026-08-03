param(
    [Parameter(Mandatory = $true)][string]$DocxPath,
    [Parameter(Mandatory = $true)][string]$PdfPath,
    [Parameter(Mandatory = $true)][int]$Format
)

$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {
    $doc = $word.Documents.Open($DocxPath, $false, $true)
    $doc.SaveAs([ref]$PdfPath, [ref]$Format)
    $doc.Close($false)
} finally {
    $word.Quit()
}
