# Arranca un PsiCore.exe ya empaquetado y comprueba que funciona.
#
#   -Exe      ruta del PsiCore.exe a probar (portable descomprimido o instalado)
#   -Version  la versión que tiene que anunciar (la del fichero VERSION)
#   -Bits     32 o 64: comprueba además que el .exe es de esa arquitectura
#
# Lo arranca en modo servidor y comprueba que el backend empaquetado contesta,
# que dice la versión correcta y que sirve el frontend compilado. También mira
# si llegó a abrir su ventana (solo informa: en una máquina sin escritorio
# puede no haberla). No prueba la conexión con un PLC ni con una base de datos.
param(
  [Parameter(Mandatory = $true)][string]$Exe,
  [Parameter(Mandatory = $true)][string]$Version,
  [int]$Bits = 0
)
$ErrorActionPreference = "Stop"

if (-not (Test-Path $Exe)) { throw "No existe $Exe" }
$Exe = (Resolve-Path $Exe).Path
Write-Host "Probando $Exe"

if ($Bits) {
  # La arquitectura está en la cabecera PE del .exe: 0x014C es x86 (32 bits)
  # y 0x8664 es x64. Se lee del fichero para no fiarse del nombre.
  $fs = [IO.File]::OpenRead($Exe)
  try {
    $br = New-Object IO.BinaryReader($fs)
    $fs.Position = 0x3C
    $pe = $br.ReadInt32()
    $fs.Position = $pe + 4
    $maquina = $br.ReadUInt16()
  } finally { $fs.Close() }
  $real = switch ($maquina) { 0x014C { 32 } 0x8664 { 64 } default { 0 } }
  Write-Host ("Arquitectura del .exe: {0} bits (máquina 0x{1:X4})" -f $real, $maquina)
  if ($real -ne $Bits) { throw "El .exe es de $real bits y se esperaba de $Bits" }
}

$p = Start-Process -FilePath $Exe -ArgumentList "--servidor" -PassThru
try {
  $ok = $false
  foreach ($i in 1..90) {
    Start-Sleep -Seconds 2
    if ($p.HasExited) { throw "PsiCore.exe terminó solo con código $($p.ExitCode)" }
    try {
      $h = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 5
      if ($h.StatusCode -eq 200) { $ok = $true; break }
    } catch { }
  }
  if (-not $ok) { throw "El backend no contestó en /health en 3 minutos" }
  Write-Host "/health -> 200"

  $api = Invoke-RestMethod -Uri "http://127.0.0.1:8000/openapi.json" -TimeoutSec 20
  Write-Host "Versión que anuncia el .exe: $($api.info.version)"
  if ($api.info.version -ne $Version) { throw "El .exe dice $($api.info.version) y VERSION dice $Version" }

  $idx = Invoke-WebRequest -Uri "http://127.0.0.1:8000/" -UseBasicParsing -TimeoutSec 20
  if ($idx.StatusCode -ne 200 -or $idx.Content -notmatch "<div id=`"root`"") {
    throw "El .exe no sirve el frontend compilado"
  }
  Write-Host "Frontend servido por el .exe: OK"

  # La ventana. Si el proceso tiene una ventana principal con título, la
  # ventana nativa (WebView2) se llegó a crear. Solo se informa.
  $titulo = ""
  foreach ($i in 1..15) {
    Start-Sleep -Seconds 2
    $p.Refresh()
    if ($p.HasExited) { break }
    if ($p.MainWindowTitle) { $titulo = $p.MainWindowTitle; break }
  }
  if ($titulo) { Write-Host "Ventana abierta: '$titulo'" }
  else { Write-Host "AVISO: no se vio la ventana del programa en 30 segundos (no se da por fallo)." }
} finally {
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
  Start-Sleep -Seconds 3
  $log = "$env:ProgramData\PsiCore\datos\registro\psi_core.log"
  if (Test-Path $log) { Write-Host "--- psi_core.log (final)"; Get-Content $log -Tail 30 }
}
