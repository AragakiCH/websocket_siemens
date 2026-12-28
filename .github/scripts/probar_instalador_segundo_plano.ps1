# Prueba el instalador de Psi Core con el programa EN SEGUNDO PLANO.
#
#   -Instalador   ruta del PsiCore_Setup_<v>.exe
#   -Bits         32 o 64 (dónde instala)
#   -YaInstalado  no instala al empezar: el paso anterior ya lo hizo
#
# Desde la 1.6.9 cerrar la ventana no apaga el programa, así que al
# actualizar o desinstalar lo normal es que esté en marcha aunque no se vea.
# Se comprueba, con el programa instalado y arrancado como arranca con
# Windows (--segundo-plano):
#
#   1. que queda apuntado en el arranque de Windows del usuario
#   2. que instalar ENCIMA en silencio lo apaga solo y termina bien
#   3. que desinstalar en silencio lo apaga, lo borra y quita el arranque
#
# Deja el equipo SIN Psi Core instalado.
param(
  [Parameter(Mandatory = $true)][string]$Instalador,
  [int]$Bits = 64,
  [switch]$YaInstalado
)
$ErrorActionPreference = "Stop"

$Instalador = (Resolve-Path $Instalador).Path
$dir = if ($Bits -eq 32) { "${env:ProgramFiles(x86)}\Psi Core" } else { "$env:ProgramFiles\Psi Core" }
$exe = "$dir\PsiCore.exe"
$run = "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run"
$registro = "$env:ProgramData\PsiCore\datos\registro\psi_core.log"

function Salud {
  try {
    $h = Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing -TimeoutSec 5
    return $h.StatusCode -eq 200
  } catch { return $false }
}

function Instalar([string]$nombre) {
  $log = Join-Path $env:RUNNER_TEMP "$nombre.log"
  $p = Start-Process -FilePath $Instalador -ArgumentList "/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/LOG=`"$log`"" -PassThru
  if (-not $p.WaitForExit(600000)) {
    Stop-Process -Id $p.Id -Force
    if (Test-Path $log) { Get-Content $log -Tail 60 | ForEach-Object { Write-Host $_ } }
    throw "El instalador no terminó en 10 minutos (¿una ventana esperando respuesta?)"
  }
  if ($p.ExitCode -ne 0) {
    if (Test-Path $log) { Get-Content $log -Tail 60 | ForEach-Object { Write-Host $_ } }
    throw "El instalador terminó con código $($p.ExitCode)"
  }
  return $log
}

function ArrancarEscondido {
  $p = Start-Process -FilePath $exe -ArgumentList "--servidor","--segundo-plano" -PassThru
  foreach ($i in 1..90) {
    Start-Sleep -Seconds 2
    if ($p.HasExited) { throw "PsiCore.exe terminó solo con código $($p.ExitCode)" }
    if (Salud) { break }
  }
  if (-not (Salud)) { throw "El backend no contestó en /health en 3 minutos" }
  # Hasta que el icono está puesto no atiende la orden de salir con orden.
  Start-Sleep -Seconds 8
  $p.Refresh()
  if ($p.MainWindowTitle) { throw "Arrancó con --segundo-plano y enseña la ventana '$($p.MainWindowTitle)'" }
  Write-Host "  en marcha y escondido (proceso $($p.Id)), /health -> 200"
  return $p
}

function EsperarQueTermine($p, [string]$que) {
  if (-not $p.WaitForExit(30000)) {
    Stop-Process -Id $p.Id -Force
    throw "$que y Psi Core seguía en marcha 30 segundos después"
  }
  Start-Sleep -Seconds 2
  if (Salud) { throw "$que y el backend sigue contestando" }
}

try {
  if (-not $YaInstalado) {
    Write-Host "0. Instalación nueva"
    Instalar "segundo-plano-0" | Out-Null
  }
  if (-not (Test-Path $exe)) { throw "No está instalado $exe" }
  if (Salud) { throw "Ya hay algo contestando en el puerto 8000 antes de empezar" }

  Write-Host "1. Arranque como con Windows"
  $p = ArrancarEscondido
  $orden = (Get-ItemProperty -Path $run -Name PsiCore -ErrorAction SilentlyContinue).PsiCore
  Write-Host "  arranque de Windows: $orden"
  if (-not $orden -or $orden -notlike "*$exe*" -or $orden -notlike "*--segundo-plano*") {
    throw "No quedó apuntado en el arranque de Windows con --segundo-plano"
  }

  Write-Host "2. Instalar encima, en silencio, con el programa en segundo plano"
  $log = Instalar "segundo-plano-encima"
  EsperarQueTermine $p "Se instaló encima"
  if (-not (Select-String -Path $log -Pattern "Pidiendo a Psi Core que salga" -Quiet)) {
    throw "El instalador no pidió a Psi Core que saliera"
  }
  if (-not (Test-Path $exe)) { throw "Tras instalar encima falta $exe" }
  Write-Host "  el instalador lo apagó y terminó bien"

  Write-Host "3. Desinstalar en silencio con el programa en segundo plano"
  $p = ArrancarEscondido
  $d = Start-Process -FilePath "$dir\unins000.exe" -ArgumentList "/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART" -PassThru
  if (-not $d.WaitForExit(300000)) {
    Stop-Process -Id $d.Id -Force
    throw "El desinstalador no terminó en 5 minutos (¿una ventana esperando respuesta?)"
  }
  foreach ($i in 1..60) { if (-not (Test-Path $exe)) { break }; Start-Sleep -Seconds 2 }
  EsperarQueTermine $p "Se desinstaló"
  if (Test-Path $exe) { throw "Tras desinstalar sigue estando $exe" }
  $orden = (Get-ItemProperty -Path $run -Name PsiCore -ErrorAction SilentlyContinue).PsiCore
  if ($orden) { throw "Tras desinstalar sigue apuntado en el arranque de Windows: $orden" }
  if (-not (Test-Path "$env:ProgramData\PsiCore\datos")) { throw "Desinstalar borró la carpeta de datos" }
  Write-Host "  el desinstalador lo apagó, lo borró y quitó el arranque con Windows; los datos siguen"
  Write-Host "Todo bien: el instalador convive con el segundo plano."
} catch {
  if (Test-Path $registro) { Write-Host "--- psi_core.log (final)"; Get-Content $registro -Tail 40 }
  Get-Process PsiCore -ErrorAction SilentlyContinue | Stop-Process -Force
  throw
}
