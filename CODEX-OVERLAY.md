# Jugar a PoE 2 con Codex

Abre el proyecto en Codex y ejecuta `launch_overlay.vbs`. El overlay arranca el servidor local si hace falta. Puedes dejar cerrada la ventana principal de Path of Assistant. El acceso a ella sigue disponible para importar builds, consultar el árbol o tocar los ajustes.

## Una partida

1. Con PoE 2 en primer plano, abre el panel con la tecla que hayas configurado. Selecciona **Quick AI**.
2. Usa **Nuevo chat** para separar personajes o ideas de grupo. El primer envío crea un hilo de Codex en la carpeta del proyecto. **Vincular chat** recupera un hilo existente de esa misma carpeta en su propia sesión. **Abrir en Codex** abre el hilo vinculado. Si aún no has enviado nada, abre un borrador independiente.
3. Prueba «Dame una pista sin spoilers y una prueba de dos minutos». Para estudiar sinergias marca **Theorycraft**. Con los perfiles activos, las consultas normales y rápidas piden esfuerzo bajo y prioridad Fast. Theorycraft pide esfuerzo alto y servicio estándar. La disponibilidad depende de la cuenta y del modelo.
4. Copia un objeto con **Ctrl+C** en el juego. La comparación usa la sesión seleccionada. Para calcular el efecto sobre tu personaje, importa y guarda la build en Path of Building 2 y sincronízala con esa sesión.
5. Puedes continuar el mismo hilo en Codex. El overlay consulta los últimos 40 turnos al recuperar el foco y cada seis segundos con el chat visible e inactivo. Si el escritorio conserva una vista antigua, vuelve a abrir el hilo. Los mensajes anteriores a la primera vinculación se conservan en la base de datos local.

### Cuando el escritorio mantiene abierto el hilo

Si Codex conserva la escritura aunque haya terminado de responder, Quick AI muestra **En cola en Codex…**. Envía tu pregunta una sola vez al mismo hilo. El escritorio puede tardar unos segundos en recogerla. La respuesta se muestra al terminar. Si ya hay un turno activo, espera a que acabe.

La cola usa los permisos, el modelo y el esfuerzo del hilo de escritorio. En esa ruta se envían el texto y las imágenes de tu pregunta. El contexto adicional de la build no se adjunta a la cola. Codex puede consultar los datos del juego mediante `poe2_overlay_context` si tiene configurado el MCP. Con el control directo del overlay se mantienen los perfiles de juego y el contexto adicional.

Si pulsas **Parar** antes de que el escritorio recoja la pregunta, el overlay intenta retirar solo tu envío pendiente. Una vez recogida, puedes detener la respuesta en Codex. En caso de desconexión, comprueba el historial antes de repetir la pregunta.

Un chat de grupo sirve para razonar sobre varias builds en este equipo. No da acceso a otros jugadores ni se conecta a Discord.

Los chats de proyecto usan los permisos de la instancia de Codex que los ejecuta. Si pides editar archivos o instalar programas, Codex puede hacerlo con esos permisos. El overlay inicia su propio proceso de Codex y no aprueba solicitudes de permisos por ti. Si un hilo ya abierto conserva instrucciones de una versión anterior, vuelve a enviar tu petición desde Quick AI después de reiniciar el overlay.

## Instalar desde este fork

Clona el repositorio y sigue la instalación manual de [SETUP.md](SETUP.md) para el entorno completo, con Python 3.11 o posterior, Node, WebView2 y Codex autenticado. Compila el frontend con `npm ci` y `npm run build` en `frontend`. Abre la raíz del repositorio como proyecto local de Codex. Se necesita una versión con `codex app-server`, los métodos de proyectos y los enlaces `codex://`.

Selecciona Codex en los ajustes si ya habías elegido otro proveedor. En `backend/.env` puedes activar los chats y perfiles con esta configuración de ejemplo para la app de Windows. Cambia el modelo por uno disponible en tu cuenta.

```dotenv
CLI_PROVIDER=codex
CODEX_BIN=codex-desktop
CODEX_PROJECT_CHATS=true
CODEX_GAMEPLAY_PROFILES=true
CODEX_FAST_MODEL=gpt-6.3-astra
CODEX_AUTO_MODEL=gpt-6.3-astra
CODEX_DEEP_MODEL=gpt-6.3-astra
```

Reinicia el servidor tras cambiar la configuración. `codex-desktop` busca la instalación actual de Windows, incluso tras actualizar la app. Para usar la CLI instalada en el PATH puedes poner `CODEX_BIN=codex`. Si desactivas `CODEX_PROJECT_CHATS`, vuelve el modo CLI habitual.

Para consultar datos del árbol, PoB2, la wiki o la última comparación desde Codex, registra [poe2-oracle](mcp-setup.md) en el proyecto. El servidor MCP por sí solo carece de los paneles interactivos, el árbol visual, el equipo, las gemas, arrastrar al chat y los entornos de builds.

## Dictado y lectura opcionales

Desde `backend`, en PowerShell, instala las dependencias y descarga una vez el modelo multilingüe de Whisper.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-voice.txt
.\.venv\Scripts\python.exe -m app.local_voice --install
```

En Quick AI pulsa **Dictar**, concede acceso al micrófono si Windows lo solicita y termina la grabación. Puedes editar el texto antes de enviarlo. Cada toma dura hasta 29 segundos. El envío automático y **Leer respuestas** son opcionales. La lectura requiere una voz de escritorio de Windows en español.

El audio se procesa localmente en memoria. Al enviar una consulta, Codex recibe el texto, los adjuntos y el contexto de la build, y conserva el hilo. Se pueden consultar fuentes web. Las credenciales, las asociaciones entre sesiones e hilos y las partidas se quedan fuera del repositorio. La consulta de precios en vivo sigue desactivada de forma predeterminada.
