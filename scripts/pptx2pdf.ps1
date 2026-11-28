param([string]$in, [string]$out, [string]$layoutPath)
$ErrorActionPreference = 'Stop'
$ppt = New-Object -ComObject PowerPoint.Application
try {
    $pres = $ppt.Presentations.Open($in, $true, $false, $false)
    if ($layoutPath) {
        $measurements = @(foreach ($slide in $pres.Slides) {
            foreach ($shape in $slide.Shapes) {
                if ($shape.HasTextFrame -and $shape.TextFrame2.HasText) {
                    $range = $shape.TextFrame2.TextRange
                    [pscustomobject]@{
                        page = $slide.SlideIndex
                        id = $shape.Id
                        x = $range.BoundLeft
                        y = $range.BoundTop
                        width = $range.BoundWidth
                        height = $range.BoundHeight
                        size = $range.Characters(1, 1).Font.Size
                    }
                }
            }
        })
        ConvertTo-Json -InputObject $measurements -Compress | Set-Content -LiteralPath $layoutPath -Encoding UTF8
    }
    $pres.SaveAs($out, 32)
} finally {
    if ($pres) { $pres.Close() }
    if ($ppt.Presentations.Count -eq 0) { $ppt.Quit() }
}
