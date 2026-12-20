# יוצר קיצור דרך על שולחן העבודה: "גלריית התמונות שלי" עם האייקון
$ErrorActionPreference = "SilentlyContinue"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$desktop = [Environment]::GetFolderPath("Desktop")
$name = "גלריית התמונות שלי"
$linkPath = Join-Path $desktop ($name + ".lnk")
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut($linkPath)
$link.TargetPath = Join-Path $env:SystemRoot "System32\wscript.exe"
$link.Arguments = '"' + (Join-Path $here "run-gallery.vbs") + '"'
$link.WorkingDirectory = $here
$link.IconLocation = (Join-Path $here "icon.ico") + ",0"
$link.Description = "כל התמונות שלי בגלריה אחת - חיים המלך"
$link.WindowStyle = 7
$link.Save()
if (Test-Path $linkPath) {
    Write-Host "נוצר קיצור דרך על שולחן העבודה: $name"
} else {
    Write-Host "לא הצלחתי ליצור קיצור דרך. אפשר להריץ run-gui.bat ידנית."
}
