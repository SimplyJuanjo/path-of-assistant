# Jugar a PoE 2 con Codex

Abre el proyecto en Codex y ejecuta `launch_overlay.vbs`. El overlay arranca el servidor local si hace falta. Puedes dejar cerrada la ventana principal de Path of Assistant. El acceso a ella sigue disponible para importar builds, consultar el árbol o tocar los ajustes.

## Una partida

1. Con PoE 2 en primer plano, abre el panel con la tecla que hayas configurado. Selecciona **Quick AI**.
2. Usa **Nuevo chat** para separar personajes o ideas de grupo. El primer envío crea un hilo de Codex en la carpeta del proyecto. **Vincular chat** recupera un hilo existente de esa misma carpeta en su propia sesión. **Abrir en Codex** abre el hilo vinculado. Si aún no has enviado nada, abre un borrador independiente.
3. Prueba «Dame una pista sin spoilers y una prueba de dos minutos». Para estudiar sinergias marca **Theorycraft**. Con los perfiles activos, las consultas normales y rápidas piden esfuerzo bajo y prioridad Fast. Theorycraft pide esfuerzo alto y servicio estándar. La disponibilidad depende de la cuenta y del modelo.
4. Copia un objeto con **Ctrl+C** en el juego. Para calcular el efecto sobre tu personaje, vincúlalo a la sesión seleccionada como se explica abajo.
5. Puedes continuar el mismo hilo en Codex. El overlay consulta los últimos 40 turnos al recuperar el foco y cada seis segundos con el chat visible e inactivo. Si el escritorio conserva una vista antigua, vuelve a abrir el hilo. Los mensajes anteriores a la primera vinculación se conservan en la base de datos local.

### Vincular el personaje

1. En Path of Building 2 (PoB2), autoriza el acceso habitual, selecciona tu personaje y ejecuta la importación de equipo y habilidades o la del árbol. Basta una descarga completa. Puedes dejar la build sin guardar.
2. En **Quick AI**, elige un chat sin otra build. En **Build & HUD → Sincronizar personaje**, comprueba el nombre y la liga y pulsa **Vincular**. Si solo has abierto la lista de personajes, haz una importación completa en PoB2.
3. Mira la antigüedad de la foto en **Quick AI** y pregunta «¿Qué soportes llevo ahora?». Para obtener una foto nueva con el acceso de PoB2, vuelve a importar desde PoB2. El asistente revisa el archivo cada dos segundos y recalcula los cambios en segundo plano, incluso dentro de la misma zona y al mismo nivel. Puedes saltarte **Ctrl+S** y **Refresh PoB2**. Este último botón carga el XML guardado por el usuario.

Este flujo local depende de `poe_api_response.json` de PoB2, comprobado con la versión 0.27.0 en Windows. El archivo recoge la última respuesta y puede cambiar de formato. El asistente conserva la última foto válida si recibe una lista, una respuesta incompleta o un personaje de otra liga o identidad. Los eventos de nivel y zona del juego no incluyen el equipo.

Las simulaciones del overlay se mantienen por separado. Mientras simulas, el chat puede ver ambas versiones. Al deshacer los cambios locales con el personaje vinculado recuperas su última foto válida. **Desvincular** detiene la actualización y deja la build en el chat. Usa otro chat para otro personaje.

### Actualización cada dos minutos desde PoB2

El [fork de PoB2](https://github.com/SimplyJuanjo/PathOfBuilding-PoE2/blob/dev/docs/character-refresh.md) incluye **Auto-refresh (2 min)**. Usa una carpeta privada fuera de OneDrive para ejecutarlo en modo de desarrollo. Mantén instalado también el PoB2 habitual para los cálculos del asistente.

1. En `backend/.env` indica la ruta absoluta de la carpeta `src` del fork en `POB2_AUTO_RESPONSE_DIR`. Reinicia el overlay.
2. Abre una build vacía del fork. En **Import/Export Build**, autoriza desde PoB2, selecciona el personaje y pulsa **Auto-refresh (2 min)**. Puedes minimizar esa ventana dejando la build abierta.
3. En **Build & HUD** vincula el personaje si aún no lo hiciste. La primera consulta es inmediata. Las siguientes usan el intervalo de dos minutos y respetan las pausas de GGG. En **Quick AI** puedes comprobar la edad de la respuesta.

El lector elige el archivo más reciente entre `poe_character_snapshot.json` del fork y la respuesta habitual de PoB2. Mantiene el filtro de personaje y liga. Al cerrar la build o cambiar de personaje se detiene el refresco. La última captura queda disponible. El momento en que el juego publica los cambios puede variar.

### Filtro de botín para la cazadora de arco y veneno

1. En Windows, elige el chat vinculado y entra en **Botín**. Revisa el nombre, la hora de la captura y los huecos detectados. Pulsa **Instalar y activar cambios**. Solo una sesión puede actualizar la copia local.
2. En PoE2, selecciona **PoA-Huntress** en **Opciones → Juego → Filtro de objetos**. El asistente escribe únicamente `PoA-Huntress.filter` en la carpeta de filtros de Documentos. Conserva los demás filtros y la configuración del juego.
3. Al cambiar la copia, verás un punto en **Botín**. Entra en partida y **cierra el chat del juego** para evitar enviar un borrador. Pulsa **Recargar en PoE2** una vez y comprueba la respuesta del juego. El botón envía el comando fijo `/reloaditemfilter` al cliente de Windows, que recarga el filtro seleccionado. Si el cliente ignora el comando, usa el control de recarga de las opciones del juego. La copia en disco puede ser más reciente que la que tienes activa.

El verde marca arcos y carcajes, el azul botas, anillos y amuletos, el violeta gemas de habilidad y soporte, y el dorado moneda y materiales. Se muestran los raros y se conservan alertas prioritarias de NeverSink. El filtro propone candidatos por su base y propiedades visibles. Identifica el objeto y usa **Ctrl+C** para valorar sus modificadores.

El perfil toma el personaje real de PoB2 incluso mientras simulas equipo. Comprueba los dos anillos y busca el arco en todos los sets. Ajusta el énfasis del equipo común cada diez niveles. Un hueco libre o un nuevo tramo de nivel necesita dos capturas distintas. Para dejar de destacar un hueco cubierto o considerar que has abandonado el arco se necesitan tres. Las capturas deben estar separadas al menos un minuto. Tras seis minutos sin datos recientes, se conserva la última versión y se reinicia la confirmación. Cambiar de arma activa no altera el perfil.

**Pausar cambios** deja la copia en disco. **Restaurar y pausar** recupera la versión anterior del mismo personaje cuando existe. Vuelve a recargarla en el juego. Si editas el archivo generado, el asistente detecta la diferencia y detiene las escrituras. Renombra tu versión para conservarla antes de pausar y volver a activar el filtro.

La base incluida es [NeverSink PoE2 Semi-Strict 1.0.1a](https://github.com/NeverSinkDev/NeverSink-Filter-for-PoE2/blob/8188bc662ebd8efbdf4b37acf221a10a6c776f43/NeverSink%27s%20filter%202%20-%202-SEMI-STRICT.filter), con su licencia MIT. La base se actualiza con el fork tras revisar las reglas y sus pruebas. Para regenerar después de actualizar el fork, pausa y reanuda los cambios. La generación es local y no requiere acceso a la cuenta de filtros. Según las [normas de GGG para macros](https://www.pathofexile.com/developer/docs), la actualización en segundo plano nunca debe disparar el comando.

### Descarga periódica opcional para una aplicación registrada

El acceso de PoB2 pertenece a PoB2. Para que este fork solicite datos nuevos por su cuenta hace falta que GGG registre el producto como cliente público con `account:characters` y la URL de retorno `http://127.0.0.1:17865/callback`. Consulta la [política de aplicaciones](https://www.pathofexile.com/developer/docs) y el [flujo de autorización](https://www.pathofexile.com/developer/docs/authorization).

Solo con ese registro, configura `POE2_OAUTH_CLIENT_ID` y `POE2_OAUTH_CONTACT` en `backend/.env`, reinicia el servidor y pulsa **Autorizar en GGG** en el chat vinculado. El puerto puede ajustarse con `POE2_OAUTH_REDIRECT_PORT` si coincide con el registrado. Solo se autoriza un chat a la vez. Las credenciales se mantienen en memoria y hay que autorizar otra vez al reiniciar. Las consultas se espacian al menos dos minutos y se aplazan si el servidor aplica límites. La antigüedad indica cuándo se obtuvo la respuesta. El juego puede tardar en reflejar un cambio en el servidor.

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
