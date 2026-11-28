$pythonw = (where.exe pythonw 2>$null | Select-Object -First 1)
if (-not $pythonw) {
    $pythonw = (where.exe python 2>$null | Select-Object -First 1)
}
if (-not $pythonw) {
    $pythonw = [System.IO.Path]::Combine($env:LOCALAPPDATA, 'Programs\Python\Python39\pythonw.exe')
}

$desktop = [System.Environment]::GetFolderPath('Desktop')
$shortcutPath = [System.IO.Path]::Combine($desktop, 'PDF Ink Eraser.lnk')
$entryPy = [System.IO.Path]::Combine($PSScriptRoot, 'desktop_app.py')

$wsh = New-Object -ComObject WScript.Shell
$sc = $wsh.CreateShortcut($shortcutPath)
$sc.TargetPath = $pythonw
$sc.Arguments = "`"$entryPy`""
$sc.WorkingDirectory = $PSScriptRoot
$sc.Description = "PDF Ink Eraser - Xoa chu viet tay tren phieu bai tap PDF"
$sc.Save()

Write-Host "Da tao shortcut 'PDF Ink Eraser' tren Desktop!" -ForegroundColor Green
Write-Host "Duong dan: $shortcutPath" -ForegroundColor Cyan
