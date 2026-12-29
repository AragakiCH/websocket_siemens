# Segundo plano y arranque con Windows

Desde la versión 1.6.9, en Windows, Psi Core sigue funcionando aunque se
cierre su ventana, y arranca solo al iniciar sesión sin abrirla. Vale igual
para el equipo **servidor** y para los **visores**.

## Qué cambia para quien lo usa

| Antes (hasta la 1.6.8) | Ahora |
|---|---|
| Cerrar la ventana apagaba el programa. En el servidor se dejaba de leer los PLC, de guardar el histórico y de atender a los visores. | La X **esconde** la ventana. El programa sigue en marcha y su icono queda junto al reloj de Windows. |
| Tras un apagón o un reinicio había que abrirlo a mano. | Arranca solo al iniciar sesión en Windows, **sin abrir la ventana**, y sigue donde estaba: reconecta con los PLC y con la base de datos como en cualquier arranque. |
| Abrirlo dos veces arrancaba dos copias. | Abrirlo cuando ya está en marcha **enseña la ventana** de la copia que hay. |

- **Volver a abrir la ventana:** un clic en el icono junto al reloj, o el
  acceso directo de siempre.
- **Apagarlo de verdad:** clic derecho en el icono → **Salir**. Pregunta
  antes; en el servidor avisa de que se dejará de leer los PLC.
- **Que no arranque con Windows:** clic derecho en el icono → desmarcar
  **Iniciar con Windows**. La elección se recuerda por usuario de Windows.
- **Entrar con otra cuenta sin apagarlo** (desde la 1.6.10): en el runtime,
  dentro de la ventana del programa, el botón **Salir** que está junto al de
  pantalla completa cierra la sesión y vuelve a la pantalla de usuario y
  contraseña. Ya no hace falta «Salir» en el icono para cambiar de cuenta.
  Ver `docs/VISOR_RUNTIME.md`.
- Con el runtime en pantalla, cerrar la ventana sigue preguntando antes,
  como desde la 1.6.8, pero ahora dice que el programa seguirá en segundo
  plano.
- Cuando es Windows quien cierra (apagar el equipo, cerrar sesión,
  «Finalizar tarea», el instalador al actualizar) el programa se cierra de
  verdad y sin preguntar.

Windows puede guardar el icono dentro de la flecha «^» de la barra de
tareas. Para tenerlo siempre a la vista: Configuración de Windows →
Personalización → Barra de tareas → iconos de la bandeja.

## Lo que hay que saber en un servidor

«Al iniciar Windows» es **al iniciar sesión** un usuario. Con el equipo
encendido pero parado en la pantalla de bienvenida, Psi Core todavía no
está en marcha. Para un servidor que debe volver solo tras un corte de luz
hacen falta dos cosas que no son de Psi Core:

1. En la BIOS del equipo, que encienda solo al volver la corriente.
2. En Windows, el inicio de sesión automático de la cuenta que usa Psi Core.

Arrancar antes de que nadie inicie sesión exigiría instalarlo como servicio
de Windows, que no tiene ni ventana ni icono. No está hecho.

El arranque se apunta para el usuario de Windows que **abre el programa por
primera vez** tras instalar o actualizar (clave `Run` de ese usuario, valor
`PsiCore`). Otra cuenta del mismo equipo queda apuntada cuando lo abra.

Un visor que arranca antes que el servidor (lo normal tras un apagón) ya no
se queda en la página de «no se puede contactar»: vuelve a intentarlo cada
5 segundos y entra solo cuando el servidor responde.

## Órdenes

```
PsiCore.exe --segundo-plano    arranca con la ventana escondida
PsiCore.exe --salir            apaga la copia que esté en marcha y espera
```

`--segundo-plano` se puede combinar con `--servidor` y con `--visor HOST`.
El instalador usa `--salir` antes de actualizar y antes de desinstalar.

La copia única va por **carpeta de instalación y modo**: un portable en otra
carpeta, o un visor de pruebas en el propio servidor, son programas aparte.

## Linux

Sin cambios. En Linux Psi Core no tiene ventana propia (abre el navegador)
y ya seguía en marcha al cerrarla.

## Cómo se prueba

`tools/probar_segundo_plano.py` arranca el programa en un Windows de verdad
y lo maneja desde fuera; `.github/scripts/probar_instalador_segundo_plano.ps1`
instala encima y desinstala con el programa escondido. Los lanza el flujo
«Pruebas de escritorio (segundo plano)» en cada cambio de `desktop/`.

No está cubierto: ver el icono en la barra, usar su menú con el ratón, un
reinicio real del equipo, ni nada con un PLC conectado.

El código y el porqué de cada decisión están en `desktop/segundo_plano.py`.
