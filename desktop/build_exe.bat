@echo off
REM ======================================================================
REM build_exe.bat - Empaqueta Psi Core para instalarlo en otros equipos.
REM
REM   dist\PsiCore\PsiCore.exe        aplicacion de escritorio (carpeta)
REM   dist\PsiCore_portable.zip       version portable, sin instalar
REM   dist\PsiCore_Setup_<version>.exe instalador (si hay Inno Setup)
REM
REM 64 O 32 BITS: lo decide el Python del venv con el que se ejecuta. Con un
REM Python de 64 bits sale la aplicacion de 64 (la normal). Con uno de 32
REM sale la de 32, que funciona en Windows de 32 y de 64 bits, y sus ficheros
REM llevan el sufijo _x86 para no pisar a los otros:
REM   dist\PsiCore_portable_x86.zip
REM   dist\PsiCore_Setup_<version>_x86.exe
REM Las dependencias de la de 32 bits se instalan con un tope (ver
REM desktop\restricciones_win32.txt):
REM   pip install --prefer-binary -c desktop\restricciones_win32.txt -r requirements.txt -r requirements-desktop.txt
REM
REM Ejecutar desde la RAIZ del proyecto con el venv activo:
REM   desktop\build_exe.bat
REM ======================================================================
setlocal
cd /d "%~dp0.."

REM  La arquitectura la marca el interprete: PyInstaller empaqueta el Python
REM  con el que corre, asi que no hay forma de sacar un .exe de 32 bits desde
REM  un Python de 64 ni al reves. Se pregunta aqui una vez y de ello salen el
REM  nombre del ZIP, el del instalador y el modo en que instala Inno Setup.
set "PSI_ARQ=x64"
set "PSI_SUFIJO="
python -c "import sys; sys.exit(1 if sys.maxsize < 2**32 else 0)"
if errorlevel 1 (
    set "PSI_ARQ=x86"
    set "PSI_SUFIJO=_x86"
)
echo.
echo Arquitectura del Python de este venv: %PSI_ARQ%

echo.
echo [1/5] Dependencias de empaquetado...
pip install pyinstaller pywebview >nul
if errorlevel 1 goto :error

REM  Paquetes que el .spec declara como hidden import y que, si faltan,
REM  PyInstaller da por perdidos con un ERROR de una linea en mitad de 400
REM  lineas de log... y sigue adelante. El .exe sale, arranca, y falla
REM  DESPUES, en el equipo del cliente:
REM
REM    tzdata    Windows no trae base de datos de zonas horarias. Sin ella,
REM              settings.zona_horaria() se cae a UTC con un aviso en el log
REM              y TODAS las horas salen desfasadas. Nada se rompe, que es lo
REM              peor que puede pasar.
REM    aiomysql  La pantalla de conexion ofrece MySQL. Sin el paquete, elegirlo
REM    asyncpg   o PostgreSQL da un error de driver al conectar, no antes.
REM
REM  Aqui solo se AVISA: instalarlos a la fuerza cambiaria el entorno de quien
REM  compila sin pedirselo. El aviso sale al principio y con la orden exacta.
python -c "import importlib.util,sys; f=[m for m in ('tzdata','aiomysql','asyncpg') if importlib.util.find_spec(m) is None]; sys.exit(0) if not f else (print('   *** FALTAN en este venv: '+', '.join(f)), sys.exit(1))"
if errorlevel 1 (
    echo    *** El .exe se generara igualmente, pero sin eso:
    echo    ***   - tzdata    todas las horas saldran en UTC, sin avisar
    echo    ***   - aiomysql  MySQL fallara al conectar
    echo    ***   - asyncpg   PostgreSQL fallara al conectar
    echo    *** Para incluirlos:  pip install -r requirements-desktop.txt
    echo.
)

REM  ── Drivers de PLC: aqui SI se aborta ─────────────────────────────────
REM
REM  pycomm3   Allen-Bradley por EtherNet/IP.
REM  snap7     Siemens por S7comm (S7-1200 sin OPC UA, S7-300/400).
REM
REM  Un driver que se importa DENTRO de una funcion (solo cuando hay un PLC
REM  de esa marca) esta en `hiddenimports` del .spec, pero eso solo sirve si
REM  el paquete EXISTE en el venv que compila: PyInstaller no puede meter lo
REM  que no encuentra. Si falta, deja una linea en
REM  build\psi_core\warn-psi_core.txt ("missing module named pycomm3") y
REM  genera el .exe igual. El resultado fue este: la ventana ofrece
REM  Allen-Bradley, se pulsa Identificar y sale
REM  "ModuleNotFoundError: No module named 'pycomm3'". Un .exe que anuncia
REM  una marca y no puede hablar con ella no vale la pena generarlo.
python -c "import importlib.util,sys; f=[m for m in ('pycomm3','snap7') if importlib.util.find_spec(m) is None]; sys.exit(0) if not f else (print('   *** FALTAN los drivers de PLC en este venv: '+', '.join(f)), sys.exit(1))"
if errorlevel 1 (
    echo    *** SE ABORTA: el .exe saldria sin poder conectar con esa marca de PLC.
    echo    *** Instalalos en ESTE venv y vuelve a ejecutar:
    echo    ***     pip install -r requirements-desktop.txt
    echo.
    goto :error
)

echo [2/5] Compilando el frontend React...
REM  El 'set' de abajo NO puede ir dentro de un bloque entre parentesis:
REM  cmd.exe expande %errorlevel% al PARSEAR el bloque entero, no al ejecutar
REM  cada linea, asi que guardaria el valor de antes de lanzar npm. Por eso
REM  aqui se usa un salto y no un 'if ... ( ... )'.
if exist frontend\node_modules goto :hay_modules
echo    node_modules no existe: npm install...
pushd frontend
call npm install
set "NPM_ERR=%errorlevel%"
popd
if not "%NPM_ERR%"=="0" (
    echo    *** 'npm install' fallo con codigo %NPM_ERR%.
    goto :error
)
:hay_modules

REM  ATENCION AL 'popd' Y AL 'errorlevel'.
REM
REM  Esto antes era una sola linea encadenada con &&:
REM      pushd frontend ^&^& call npm run build ^&^& popd
REM  y tenia dos fallos que se tapaban entre si. Si npm fallaba, el popd nunca
REM  se ejecutaba (el && corta la cadena), asi que el script seguia dentro de
REM  frontend\ y el mensaje de error posterior apuntaba al sitio equivocado.
REM  Y el codigo de salida de npm no se miraba en ningun momento.
REM
REM  Consecuencia real: un build de React roto no detenia el empaquetado. Se
REM  generaba el .exe con el frontend de la vez ANTERIOR, sin un solo error
REM  visible, y se repartia a los equipos creyendo que llevaba los ultimos
REM  cambios.
pushd frontend
call npm run build
set "NPM_ERR=%errorlevel%"
popd
if not "%NPM_ERR%"=="0" (
    echo.
    echo    *** 'npm run build' fallo con codigo %NPM_ERR%.
    echo    *** SE ABORTA. Si continuara, empaquetaria el frontend de la vez
    echo    *** anterior y repartirias un .exe sin tus ultimos cambios.
    goto :error
)
if not exist frontend\dist\index.html (
    echo    *** El build de React no genero frontend\dist\index.html
    goto :error
)

REM  Segunda red de seguridad: ningun fuente puede ser mas nuevo que el bundle
REM  que se acaba de generar. Si lo es, npm dijo que todo fue bien pero no
REM  emitio esos cambios, y el .exe saldria viejo igualmente.
echo    Comprobando que el bundle incluye todos los fuentes...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$b = (Get-Item 'frontend\dist\index.html').LastWriteTime;" ^
  "$viejos = Get-ChildItem 'frontend\src' -Recurse -File -Include *.ts,*.tsx,*.js,*.jsx,*.css,*.svg -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -gt $b };" ^
  "if ($viejos) { Write-Host ''; Write-Host '   *** Estos fuentes son MAS NUEVOS que el bundle compilado:'; $viejos | ForEach-Object { Write-Host ('       ' + $_.FullName.Substring((Get-Location).Path.Length + 1)) }; exit 1 }; exit 0"
if errorlevel 1 (
    echo.
    echo    *** El bundle NO contiene esos cambios, asi que el .exe tampoco.
    echo    *** Revisa la salida de 'npm run build' mas arriba.
    goto :error
)

echo [3/5] Generando PsiCore.exe...
REM Modo CARPETA, no un solo archivo: un onefile se descomprime entero en
REM %TEMP% en cada arranque (5-15 s) y algunos antivirus lo marcan por eso.
pyinstaller desktop\psi_core.spec --noconfirm --distpath dist --workpath build
if errorlevel 1 goto :error
if not exist dist\PsiCore\PsiCore.exe goto :error

echo [4/5] Empaquetando la version portable (ZIP)...
set "PSI_ZIP=dist\PsiCore_portable%PSI_SUFIJO%.zip"
if exist "%PSI_ZIP%" del /q "%PSI_ZIP%"

REM  Compress-Archive escribe sus errores en el flujo de errores de PowerShell
REM  pero NO devuelve un codigo de salida distinto de cero, asi que el
REM  'if errorlevel 1' de antes nunca saltaba: se volcaba media pantalla de
REM  excepciones en rojo y justo despues el script decia que todo iba bien.
REM
REM  El fallo tipico es que Psi Core siga abierto de una prueba anterior:
REM  Windows mantiene bloqueado _internal\base_library.zip y no se puede leer.
REM  Con try/catch y 'exit 1' el aviso sale limpio y explicando que hacer.
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "try { Compress-Archive -Path 'dist\PsiCore\*' -DestinationPath '%PSI_ZIP%' -Force -ErrorAction Stop; exit 0 }" ^
  "catch { Write-Host ('   ' + $_.Exception.Message); exit 1 }"
if errorlevel 1 (
    echo.
    echo    *** No se pudo crear el ZIP portable. El .exe y el instalador SI
    echo    *** se han generado, asi que esto no bloquea nada.
    echo    *** Causa casi segura: Psi Core esta abierto y Windows tiene sus
    echo    *** ficheros bloqueados. Cierralo y vuelve a ejecutar el build,
    echo    *** o comprueba con:   tasklist ^| findstr PsiCore
    echo.
)

echo [5/5] Generando el instalador...
REM Fuente unica de la version: el fichero VERSION de la raiz. Se la pasamos
REM al compilador para que el instalador y la aplicacion no se descuadren.
set "PSI_VERSION=1.1.0"
if exist VERSION set /p PSI_VERSION=<VERSION
set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not exist "%ISCC%" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%ISCC%" (
    "%ISCC%" /DMiVersion=%PSI_VERSION% /DMiArq=%PSI_ARQ% desktop\instalador.iss
    if errorlevel 1 goto :error
) else (
    echo.
    echo    Inno Setup 6 no esta instalado: se omite el instalador.
    echo    Descargalo de https://jrsoftware.org/isdl.php y vuelve a
    echo    ejecutar este script. Mientras tanto, usa el ZIP portable.
)

echo.
echo ============================================================
echo  LISTO.
echo.
echo  PARA INSTALAR EN OTRO EQUIPO
echo    dist\PsiCore_Setup_%PSI_VERSION%%PSI_SUFIJO%.exe   -^> doble clic, siguiente-siguiente
echo    %PSI_ZIP%      -^> descomprimir y ejecutar PsiCore.exe
echo.
echo  QUE NECESITA EL EQUIPO DE DESTINO
if "%PSI_ARQ%"=="x86" echo    Windows 10 de 32 bits, o Windows 10/11 de 64. Nada mas para arrancar.
if not "%PSI_ARQ%"=="x86" echo    Windows 10/11 de 64 bits. Nada mas para arrancar el programa.
echo    Para usar SQL Server hacen falta ademas dos cosas que la propia
echo    aplicacion detecta y explica en la pantalla de acceso:
echo      - ODBC Driver 18 for SQL Server  (unos 5 MB, de Microsoft)
echo      - SQL Server Express             (si la base va en ese mismo PC)
echo.
echo  DONDE QUEDAN LOS DATOS
echo    C:\ProgramData\PsiCore\datos
echo    PLCs, pantallas, conexiones, cuentas, alarmas y recetas.
echo    NO se borra al desinstalar ni al instalar una version nueva.
echo    Copia de seguridad: Configuracion -^> Carpeta de datos -^> Descargar
echo.
echo  SI ALGO FALLA AL ARRANCAR
echo    C:\ProgramData\PsiCore\datos\registro\psi_core.log
echo ============================================================
goto :fin

:error
echo.
echo *** ERROR en el proceso de build. Revisa el mensaje anterior. ***
endlocal
exit /b 1

:fin
endlocal
