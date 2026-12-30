Aplicación de escritorio de Psi Core, versión @VERSION@.

## Qué descargar

| Tu equipo | Archivo |
|---|---|
| **Windows de 64 bits** (Windows 10 y 11). Es el de casi todos los equipos. | `PsiCore_Setup_@VERSION@_win64.exe` |
| **Windows de 32 bits**. También funciona en un Windows de 64 bits. | `PsiCore_Setup_@VERSION@_win32.exe` |
| **Linux de 64 bits, Intel o AMD** (Ubuntu 22.04, Debian 12 o más nuevos) | `PsiCore_@VERSION@_linux_x64.tar.gz` |
| **Linux de 64 bits, ARM** (Ubuntu 22.04, Debian 12 o más nuevos) | `PsiCore_@VERSION@_linux_arm64.tar.gz` |

Los `.exe` son instaladores: doble clic y siguiente. Si ya hay una versión anterior instalada la actualizan, y los datos (PLCs, pantallas, conexiones y cuentas) se conservan.

Los `_portable.zip` son el mismo programa de Windows sin instalador: se descomprimen y se abre `PsiCore.exe`.

Los `.tar.gz` de Linux se descomprimen y se ejecuta `PsiCore/PsiCore`. En Linux la aplicación se abre en el navegador (Chrome, Chromium o Edge en modo ventana si están instalados); no lleva ventana propia. Las instrucciones van dentro, en `LEEME.txt`.

## A tener en cuenta

- Desde la 1.7.1, en Alarmas, el tag de «Reset al reconocer» se puede escribir a mano hasta el final: se guarda al elegirlo de la lista, con Enter o al salir de la casilla, ya no a mitad de escribirlo (en la 1.7.0 eso daba «No se pudo guardar» y la lista de alarmas desaparecía un momento). La barra de Alarmas tiene además «Condición por defecto» y «Reset por defecto»: con qué condición nace una alarma nueva y qué se escribe en un reset recién puesto. No cambian las alarmas ni los resets que ya existen, y se recuerdan en cada equipo.
- Desde la 1.7.0, en Alarmas, la columna «Reset al reconocer» deja elegir qué se escribe en el tag al reconocer la alarma: Pulso (1 y, un segundo después, 0: lo de siempre), Poner a 1, Poner a 0 o Invertir. Si el tag es un entero, la casilla «Bits» limita la acción a esos bits y deja los demás como estén. Las alarmas que ya tenían un tag de reset siguen mandando un pulso.
- Desde la 1.6.10, el runtime abierto en la ventana del programa (servidor o visor) tiene un botón «Salir» junto al de pantalla completa: cierra la sesión y vuelve a la pantalla de usuario y contraseña, para entrar con otra cuenta sin apagar Psi Core. En un navegador ese botón no aparece.
- En Windows, desde la 1.6.9, cerrar la ventana no apaga Psi Core: sigue en segundo plano con su icono junto al reloj, y arranca solo al iniciar sesión en Windows sin abrir la ventana. Para apagarlo del todo: clic derecho en ese icono y «Salir». El arranque con Windows se quita en ese mismo menú.
- En un Windows de 64 bits conviene el instalador de 64 bits. El de 32 es para equipos que no pueden usar el otro; no se instala encima de uno de 64.
- Está pensado para Windows 10 y 11. En Windows 8.1 no está probado, y Windows 7 no es compatible.
- Para conectar con SQL Server hace falta además el «ODBC Driver 18 for SQL Server» de Microsoft. La aplicación lo detecta y lo explica.
- `SHA256SUMS.txt` trae la huella SHA-256 de cada archivo, para comprobar que la descarga llegó entera.

Construido desde el commit @COMMIT@.
