# Torrent-Controller-Bot

**VERSIÓN EN ESPAÑOL** | [ENGLISH VERSION](README.en.md)

[![](https://badgen.net/badge/icon/github?icon=github&label)](https://github.com/dgongut/torrent-controller-bot)
[![](https://badgen.net/badge/icon/docker?icon=docker&label)](https://hub.docker.com/r/dgongut/torrent-controller-bot)
[![Docker Pulls](https://badgen.net/docker/pulls/dgongut/torrent-controller-bot?icon=docker&label=pulls)](https://hub.docker.com/r/dgongut/torrent-controller-bot/)
[![Docker Stars](https://badgen.net/docker/stars/dgongut/torrent-controller-bot?icon=docker&label=stars)](https://hub.docker.com/r/dgongut/torrent-controller-bot/)
[![Docker Image Size](https://badgen.net/docker/size/dgongut/torrent-controller-bot?icon=docker&label=image%20size)](https://hub.docker.com/r/dgongut/torrent-controller-bot/)
![Github stars](https://badgen.net/github/stars/dgongut/torrent-controller-bot?icon=github&label=stars)
![Github forks](https://badgen.net/github/forks/dgongut/torrent-controller-bot?icon=github&label=forks)
![Github last-commit](https://img.shields.io/github/last-commit/dgongut/torrent-controller-bot)
![Github last-commit](https://badgen.net/github/license/dgongut/torrent-controller-bot)

![Portada](assets/cover-es.png)

Lleva el control de tu gestor de torrents desde un único lugar.

<!-- dockerhub:skip -->
<table>
  <tr>
    <th width="33%">📋 <code>/list</code></th>
    <th width="33%">🧲 Ficha de un torrent</th>
    <th width="33%">📥 Añadir</th>
  </tr>
  <tr>
    <td><img src="assets/list-es.png" alt="Listado de torrents"></td>
    <td><img src="assets/detail-es.png" alt="Ficha de un torrent, con sus botones"></td>
    <td><img src="assets/add-es.png" alt="Elegir dónde se descarga un torrent"></td>
  </tr>
</table>
<!-- /dockerhub:skip -->

- ✅ Panel de control con estado general: velocidades, espacio libre, datos transferidos en la sesión y desde siempre, y torrents agrupados por estado
- ✅ Tamaño total de los torrents de cada listado, filtro o búsqueda
- ✅ Listado de torrents con filtros (descargando, compartiendo, pausados, completados, con error...) y paginación, ordenable por fecha, nombre, tamaño, progreso, ratio, velocidad o última actividad
- ✅ Búsqueda de torrents por nombre o por ruta
- ✅ Añadir torrents enviando un fichero `.torrent`, un enlace magnet o una URL a un fichero `.torrent`, eligiendo la carpeta de descarga
- ✅ Cola de añadidos: si el gestor no responde (está ocupado moviendo datos, reiniciándose...), lo que envías queda en cola, sobrevive a un reinicio del bot y se añade solo en cuanto el gestor responde
- ✅ Arranca aunque el gestor no responda todavía (por ejemplo, si el bot arranca antes que él): avisa en el mensaje de arranque, se conecta solo en cuanto el gestor responde y te lo dice
- ✅ Pausar, reanudar, verificar, reanunciar al tracker y borrar torrents (con o sin sus datos)
- ✅ Mover torrents de carpeta con aviso al terminar el movimiento
- ✅ Límites por torrent: hasta qué ratio compartir cada uno (el del gestor, sin límite, 0.5, 1, 2 u otro valor) y su velocidad de bajada y subida, y el ratio del propio gestor desde los ajustes
- ✅ Límites por tracker: ratio y velocidad para todos los torrents de un tracker, los que ya tiene y los que vayan llegando (por ejemplo, compartir sin fin en los privados y poco en los públicos), desde los ajustes o desde el filtro de ese tracker
- ✅ Renombrado con sugerencia automática para películas y series (`The.Matrix.1999.1080p.mkv` → `The Matrix (1999) - 1080p.mkv`)
- ✅ Renombrado de las carpetas y archivos que hay dentro de un torrent, uno a uno o en lote, arrastrando los subtítulos
- ✅ Elegir qué archivos se descargan y con qué prioridad, uno a uno o una carpeta entera (por ejemplo, bajar solo unos capítulos de una temporada), viendo cuánto lleva cada archivo
- ✅ Series completas: renombra de una vez la carpeta, las subcarpetas de temporada y los episodios
- ✅ Acciones masivas sobre un filtro o búsqueda: reanudar, pausar, verificar, reanunciar, borrar, mover todos o fijarles el límite de ratio y de velocidad
- ✅ Filtro de torrents por tracker e información del tracker en el detalle de cada torrent
- ✅ Categorías de qBittorrent: filtrar por ellas, asignarlas y elegirlas al añadir un torrent
- ✅ Ajustes del gestor: modo tortuga (y sus límites) y límites de velocidad de subida/bajada
- ✅ Notificaciones de descarga completada, de errores en torrents, de torrents añadidos fuera del bot y de torrents que dejan de compartir al llegar a su límite de ratio, con un botón para que sigan compartiendo (activables desde los ajustes)
- ✅ Quitar del gestor los torrents que dejan de compartir al llegar a su límite (de ratio o de tiempo compartiendo), sin tocar los ficheros descargados, con aviso opcional (desactivado por defecto)
- ✅ Descarga automática sin preguntar la carpeta, que se puede elegir
- ✅ Renombrado automático al añadir un torrent, opcionalmente también de las subcarpetas y archivos que contiene y de los torrents añadidos fuera del bot (activable desde los ajustes)
- ✅ Sustituir una versión anterior: si añades algo que ya tenías, te ofrece borrar el anterior (con sus datos) cuando termine la descarga, o lo hace solo. También a mano desde la ficha, y esperando a que lleve unos días compartiendo
- ✅ Carpeta de la serie: un episodio nuevo se ofrece (o va directo, si lo activas) a la carpeta donde ya tienes los anteriores, y una serie nueva puede ir a su propia carpeta
- ✅ Mover automático: cuando la carpeta de descargas se queda sin espacio, mueve los torrents más antiguos a otra carpeta con la misma estructura (por ejemplo de un SSD a los discos)
- ✅ Aviso si el torrent que añades puede no caber en el disco
- ✅ Ajustes del bot persistentes entre reinicios (volumen `/config`)
- ✅ Notificación al administrador al arrancar el bot
- ✅ Diseñado para bibliotecas grandes (probado con más de 10.000 torrents)
- ✅ Imagen multiarquitectura (amd64, arm64, armv7…) compatible con Raspberry Pi, NAS y servidores estándar
- ✅ Soporte de idiomas (Spanish, English)

Actualmente soporta **Transmission**, **qBittorrent**, **Deluge** y **Download Station de Synology** como gestores de torrents. La arquitectura interna es agnóstica al cliente, por lo que en el futuro podrán añadirse otros gestores. No todos ofrecen las mismas operaciones en su API: tienes el detalle en [qué puede hacer el bot con cada gestor](#qué-puede-hacer-el-bot-con-cada-gestor).

<!-- dockerhub:skip -->
¿Lo buscas en [![](https://badgen.net/badge/icon/docker?icon=docker&label)](https://hub.docker.com/r/dgongut/torrent-controller-bot)?
<!-- /dockerhub:skip -->
<!-- dockerhub:only
📦 Código fuente, incidencias y documentación completa en [GitHub](https://github.com/dgongut/torrent-controller-bot).
-->

> [!IMPORTANT]
> Los mensajes llevan tablas, listas y botones dentro, algo que Telegram añadió a finales de agosto de 2026: usa una app actualizada. Una más antigua no los mostrará bien.

## Crear tu bot de Telegram

Antes de levantar el contenedor necesitas un bot propio en Telegram y conocer tu identificador de usuario.

1. Abre [@BotFather](https://t.me/BotFather) en Telegram y envía `/newbot`. Sigue las instrucciones (un nombre y un username acabado en `bot`).

> [!WARNING]
> No le pongas al bot el nombre **TCB** ni un username que lo contenga: Telegram lo asocia con términos relacionados con drogas y puede banear el bot automáticamente. Usa un nombre más descriptivo, como por ejemplo `TorrentControllerBot`.

2. BotFather te devolverá el token del bot. Guárdalo: irá en la variable `TELEGRAM_TOKEN`.
3. Para conocer tu propio chat ID (lo necesitas para `TELEGRAM_ADMIN`), habla con [@MissRose_bot](https://t.me/MissRose_bot) y envíale `/id`. Te responderá con un número, ese es tu ID.
4. *(Opcional)* Si vas a usar el bot dentro de un grupo, añádelo, hazlo administrador y obtén el chat ID del grupo de la misma forma; ese valor irá en `TELEGRAM_GROUP`.
5. *(Opcional)* Si quieres ponerle el icono oficial al bot, descarga la imagen en alta resolución [aquí](https://raw.githubusercontent.com/dgongut/pictures/main/torrent-controller-bot/torrent-controller-bot.png) y envíasela a [@BotFather](https://t.me/BotFather) usando la opción `/setuserpic`.

## Comandos disponibles

| Comando | Descripción |
|---|---|
| `/start` | Panel de control con el estado general y los torrents agrupados por estado |
| `/list` | Listado completo de torrents con filtros y paginación |
| `/find texto` | Busca torrents por nombre o por ruta, sin importar mayúsculas ni tildes. Cada palabra puede ir en cualquier orden (`/find casa papel` encuentra `La.Casa.de.Papel`); una ruta tiene que aparecer tal cual (`/find /ssd/peliculas` no encuentra `/media/Peliculas`) y lo que va entre comillas, como frase exacta (`/find "la casa"`) |
| `/add` | Añade un torrent (también puedes enviar directamente un fichero `.torrent` o un enlace magnet) |
| `/settings` | Ajustes del gestor: modo tortuga, límites de velocidad y ratio |
| `/tortuga` `/turtle` | Activa o desactiva el modo tortuga (qBittorrent y Transmission) |
| `/version` | Muestra la versión actual y el gestor al que está conectado |
| `/help` | Lista de comandos |
| `/donate` `/donors` | Dona al desarrollador / lista de donantes |

## Renombrado inteligente

<!-- dockerhub:skip -->
![Renombrar una película con la sugerencia, y una serie entera](assets/rename-es.png)
<!-- /dockerhub:skip -->

Al pulsar ✏️ Renombrar sobre un torrent, el bot intenta generar una sugerencia de nombre limpio:

- **Películas**: `The.Matrix.1999.1080p.BluRay.x264.mkv` → `The Matrix (1999) - 1080p.mkv`
- **Series**: `Operaciones Especiales Lioness [HDTV 1080p][Cap.103]` → `1x03 - Operaciones Especiales Lioness - 1080p` (soporta formatos `Cap.103`, `S01E03`, `T01E03`, `3x05` y `Temporada 1 Capitulo 3`, rangos como `Cap.101_107` o `S01E01E02`, y packs como `2ª Temporada` o `Temporada Completa 1-5`)
- **Sin año**: si una película no lo trae, la sugerencia sale sin él (`El Hoyo 2 [WEB-DL 1080p]` → `El Hoyo 2 - 1080p`). Las plantillas personalizadas no cambian: si la tuya exige `{año}`, sigue sin sugerir nada

Si no puede generar sugerencia, siempre puedes escribir el nombre manualmente.

### Series completas

En un torrent que es una carpeta, 🪄 Renombrar lo renombra todo de una vez, con previsualización antes de confirmar: la carpeta principal, las subcarpetas de temporada y los episodios.

```
Mad.Men.2007.COMPLETE.1080p.NF.WEB-DL/                  Mad Men (2007) - 1080p/
├── Mad.Men.2007.S01.NF.WEB-DL.1080P.AV1-Txv2/    →    ├── T1 - Mad Men - 1080p/
│   └── Mad.Men.S01E01.1080p.mkv                        │   └── 1x01 - Mad Men - 1080p.mkv
└── Extras/                                             └── Extras/
```

Las subcarpetas usan la plantilla de temporada (o la de series o películas si la carpeta es un episodio o una película con su año) y toman del torrent lo que les falta, así que `Temporada 2` o `S04` también se renombran. Las carpetas que no identifican nada, como `Extras` o `Subs`, se quedan como están.

### Archivos dentro del torrent

Desde el detalle de un torrent, el botón 🗂️ Archivos permite navegar por sus carpetas (entrar en una subcarpeta, subir con `📁 ..`) y renombrar la carpeta en la que estás, cada archivo uno a uno o todo lo que hay en la carpeta de golpe (con previsualización antes de confirmar). Los archivos heredan de su carpeta de temporada y del nombre del torrent lo que no llevan encima (título, año y temporada, nunca el episodio), así que un episodio suelto como `01.mkv` dentro de `Show.Name.S02.1080p` se convierte en `2x01 - Show Name - 1080p.mkv`. Los subtítulos que acompañan a un vídeo se renombran con él para no romper el emparejamiento, y todo se hace a través del gestor de torrents, por lo que el seeding se mantiene.

<!-- dockerhub:only
Las plantillas de renombrado admiten el título del episodio y el relleno con ceros: detalles en [GitHub](https://github.com/dgongut/torrent-controller-bot#título-del-episodio).
-->
<!-- dockerhub:skip -->
### Título del episodio

El campo `{titulo_episodio}` recoge el texto que va después del marcador de episodio, así que `Family.Guy.S01E01.Death.Has.a.Shadow.1080p.mkv` conserva `Death Has a Shadow`. No todos los episodios lo traen, por lo que conviene usarlo siempre entre corchetes:

```
{temporada}x{episodio.2} - {titulo}[ - {titulo_episodio}][.{extension}]
```

### Relleno con ceros

`{temporada}` y `{episodio}` admiten un sufijo `.N` que rellena el número con ceros hasta **N dígitos en total**, para que las temporadas y los episodios queden alineados:

| Plantilla | Temporada 1, episodio 7 |
|---|---|
| `{temporada}x{episodio}` | `1x7` |
| `{temporada}x{episodio.2}` | `1x07` |
| `{temporada.2}x{episodio.2}` | `01x07` |
| `{temporada.2}x{episodio.3}` | `01x007` |

Detalles a tener en cuenta:

- El número **nunca se recorta**: con `{episodio.2}`, el episodio 123 sigue siendo `123`.
- En rangos se rellena cada lado por separado, así que `S01-S08` con `{temporada.2}` da `01-08`.
- Solo funciona en `{temporada}` y `{episodio}`; en cualquier otro campo el bot rechaza la plantilla.
- `{capitulo}` no se ve afectado: mantiene siempre su formato de dos dígitos (`1x03`, `T2`).
<!-- /dockerhub:skip -->

## Sustituir una versión anterior

Si añades algo que ya tenías (una copia mejor de la misma película, por ejemplo), el mensaje de añadir te lo dice y te pregunta si quieres sustituirlo.

<!-- dockerhub:skip -->
![La pregunta al añadir una copia nueva, y la sustitución programada al terminar](assets/replace-es.png)
<!-- /dockerhub:skip -->

- 🔁 **Sustituir el anterior** la deja programada. Cuando la descarga termina, el bot borra el torrent antiguo **con sus datos** y renombra el nuevo al nombre que le tocaba (y sus subcarpetas y archivos, si el renombrado automático los incluye). Hasta entonces se puede anular desde la ficha.
- 👌 **Mantener ambos** deja los dos torrents como están, y no se vuelve a preguntar.
<!-- dockerhub:skip -->
- **Si no contestas**, la pregunta pasa al aviso de descarga completada (el mensaje de añadir se queda sin ella), y ahí se confirma antes de borrar. También pregunta solo al terminar cuando al añadir no se podía saber: con un magnet, del que aún no se conocen los archivos, o con un torrent añadido fuera del bot.
<!-- /dockerhub:skip -->

<!-- dockerhub:skip -->
El torrent antiguo no tiene que llamarse exactamente como el nuevo: si una biblioteca renombró la copia (una película que se llama `Origen (2010) - mHD.mkv` junto a una descarga `1080p`, o una serie a la que se le puso el año de la biblioteca) se reconoce como la misma y se ofrece sustituirla. Dos series del mismo título cuyos años difieren en más de dos no se emparejan (otro año es otra serie: `Doctor Who (1963)` no es `Doctor.Who.2005`), aunque el año que la biblioteca puso a una temporada no cuenta (`Loki S02 (2023)` sí es `Loki 2021 S02`), y los especiales (temporada 0) se emparejan como cualquier otra temporada. Esa oferta **nunca se hace sola**, ni con la sustitución automática activada: se confirma con el botón. El automático queda solo para la copia que se llama igual que el nombre que tomaría la nueva. No se ofrece una copia con mejor resolución que la nueva (un `2160p` junto a una descarga `1080p`; si el nombre no la dice, se mira en el de su vídeo), ni una que aún se está descargando, ni lo que solo se parece: otro volumen o parte, un programa de otra fecha, la banda sonora o los extras. Con el aviso de descarga completada desactivado solo se pregunta al añadir.
<!-- /dockerhub:skip -->

Con **«Sustituir sin preguntar si el nombre ya existe»** (en Ajustes → Sustitución, con el renombrado automático) lo hace solo al terminar la descarga y te cuenta lo que ha borrado. Nunca se sustituye un torrent que comparte ficheros con el nuevo, porque borrar sus datos borraría también la descarga nueva. Tampoco sustituye nada una descarga de la que has dejado archivos sin bajar (aunque los quites después de haber dicho que sí), ni una con menos vídeos que el torrent anterior: no es una copia completa de lo que borraría. Y la confirmación borra exactamente lo que lista, aunque mientras tanto aparezca otro torrent con ese nombre.

<!-- dockerhub:skip -->
### Apagarla

Si no quieres que el bot sustituya nada, apaga **«Permitir la sustitución»** en **Ajustes → 🔁 Sustitución**. Apagada, ni se ofrece ni se hace ninguna sustitución (tampoco sin preguntar), y el botón 🔁 **Sustituir a otro** no sale en las fichas. Lo que ya estuviera programado no se pierde ni se hace: queda en pausa, se puede anular, y sigue su curso al volver a encenderla.

### Apagar solo las sugerencias

Si prefieres que el bot no te proponga sustituciones, apaga **«Sugerir sustituciones»** en **Ajustes → 🔁 Sustitución**. No lo preguntará ni al añadir ni al terminar, pero sigues teniendo 🔁 **Sustituir a otro** en las fichas, y la automática si la tienes activada.

### Tiempo mínimo compartiendo

Muchos trackers privados exigen un tiempo mínimo compartiendo. En **Ajustes → 🔁 Sustitución** puedes elegir esos días (3, 7, 14 o los que escribas; por defecto no hay mínimo). Con un mínimo, si el torrent anterior todavía no lo ha cumplido la sustitución no se hace en el momento: queda **programada**, y el bot la hace sola cuando toca y te avisa.

Mientras espera, la ficha de los dos torrents lo dice (`🔁 Sustituirá a: … (en 5 días)` en el nuevo, `🔁 Será sustituido por: …` en el anterior) y trae el botón ↩️ **Anular sustitución**. En Ajustes → Sustitución están todas las programadas juntas, con cuánto le queda a cada una y un botón para anularla.

- Cuenta el tiempo que el torrent lleva **compartiendo**, el que da el gestor, no los días desde que se descargó. Si está en pausa ese tiempo no avanza, y la ficha lo avisa. qBittorrent solo actualiza ese dato cuando el torrent tiene actividad (un anuncio al tracker, un par), así que ahí la sustitución puede llegar unos minutos después de cumplirse.
- Si el gestor ya lo ha parado al llegar a su límite de ratio o de tiempo (o, en Download Station, la tarea está finalizada), no va a compartir más y se sustituye sin esperar.
- El mínimo es el que haya en cada momento: si lo cambias, cambia también la espera de las sustituciones ya programadas (los ajustes te dicen cuántas hay).
- Con «Quitar del gestor al llegar a su límite» activado, un torrent que está esperando para sustituir a otro no se quita aunque llegue a su límite: se quita después de sustituirlo.
- Si uno de los dos torrents desaparece del gestor antes de tiempo, la sustitución se anula sin borrar nada y te lo cuenta; si el que se va es el anterior, el nuevo se queda con el nombre que le tocaba si ha quedado libre.
- Mientras el torrent nuevo esté en error o el anterior se esté verificando, la sustitución espera.
- Se pueden **encadenar**: si A sustituye a B y B sustituye a C, cada una se hace cuando le toca. Si a B le llega la hora antes de haber sustituido a C, se borra igualmente y es A quien sustituirá a C cuando cumpla su tiempo. La ficha de B dice las dos cosas y deja anular cada una por separado.
- Las sustituciones programadas se guardan en `/config`, así que sobreviven a los reinicios del bot.

### Sustituir a mano

Cuando los nombres no coinciden el bot no puede saber que un torrent es la versión nueva de otro. Para esos casos, la ficha de cualquier torrent tiene el botón 🔁 **Sustituir a otro**: te propone los torrents con un título parecido para que elijas el antiguo (y si no es ninguno, o no hay parecidos, escribes parte de su nombre) y confirmas. El torrent antiguo se borra **con sus datos** (en el momento, o programado si hay un mínimo compartiendo que no ha cumplido) y el nuevo se queda con el nombre que tiene (salvo que el antiguo fuera justo el que ocupaba el nombre que le tocaba: entonces lo toma, y la confirmación te lo dice). También puedes marcarlo mientras el nuevo aún se está descargando: la sustitución espera a que termine. Funciona en todos los gestores, también en los que no pueden renombrar; en Download Station borrar los datos necesita el permiso de File Station, como cualquier otro borrado con datos. Nunca se sustituye un torrent que comparte datos con el nuevo.
<!-- /dockerhub:skip -->

<!-- dockerhub:skip -->
## Elegir la carpeta

Al añadir o mover torrents, y al elegir en los ajustes la carpeta automática o la de series nuevas, se busca en una tabla, como en los 🗂️ archivos de un torrent:

- Se empieza por tus favoritas (⭐) y las que más usa el gestor de torrents (📂), con cuántos torrents hay en cada una, contando sus subcarpetas. Si solo hay una, se abre directamente. Las favoritas se eligen en `/settings`.
- Tocar una carpeta entra en ella, `📁 ..` va a la de encima y **✅ Elegir esta carpeta** elige la que tienes abierta.
- **➕ Nueva carpeta** te pide un nombre, para una carpeta dentro de la que tienes abierta. No se crea hasta que la eliges y se guarda algo en ella, y la crea el gestor de torrents (en Download Station hace falta el permiso de File Station: sin él, el botón no sale).
- **📝 Escribir ruta** sirve para cualquier otra.

El bot no ve tus discos: solo conoce las carpetas que usa el gestor de torrents, tus favoritas y la automática. Las que están por encima de esas y no tienen ningún torrent propio se pueden recorrer, pero no elegir ni crear otra dentro, porque con el gestor en Docker puede que no estén montadas y lo que se moviera ahí se perdería. Si sabes que lo están, escribe la ruta. Tampoco se elige la carpeta en la que el torrent ya está.
<!-- /dockerhub:skip -->

## Carpeta de la serie

<!-- dockerhub:skip -->
![Un episodio que se propone mover con los demás, y otro que va directo](assets/series-es.png)
<!-- /dockerhub:skip -->

Cuando llega un episodio o un pack de temporada, el bot busca entre los torrents del gestor otros de la misma serie y te propone su carpeta.

<!-- dockerhub:skip -->
Para decidir que son la misma serie compara el título sin tener en cuenta mayúsculas, tildes ni puntuación (`Chicago.Fire.S14E04`, `14x03 - Chicago Fire.mkv` y `chicago fire s14e02` son la misma serie), y si los dos nombres llevan año, tiene que coincidir. Nunca hace coincidencias parciales: `Chicago Fire` y `Chicago Med` son series distintas, y una película como *El Camino: una película de Breaking Bad* no es un episodio de nada, así que no se le busca carpeta.
<!-- /dockerhub:skip -->

- **Al elegir la carpeta** (al añadir o al mover un torrent), la carpeta de la serie es un botón azul (✨) encima de las demás, que la elige de un toque.
- **Con la descarga automática**, el mensaje de torrent añadido termina con un 💡 que propone la carpeta y los botones para moverlo o descartarlo. Al moverlo, el bot edita ese mismo mensaje para que muestre la carpeta nueva.
- **Con «Episodios a la carpeta de su serie»** (dentro de la descarga automática, desactivado por defecto), el bot busca en el gestor otros episodios de la misma serie y, si no hay ninguna duda, el torrent se añade directamente en la carpeta de la serie en vez de en la automática, y el mensaje lleva un botón ↩️ Deshacer. Solo ocurre cuando hay una única carpeta con el nombre de la serie; si hay dudas (dos carpetas posibles, o una carpeta común como `/media/series`), te la propone en lugar de decidir por ti. Opcionalmente se aplica también a los torrents añadidos fuera del bot, que en ese caso sí se mueven, porque ya están en el gestor.
- **Con «Carpeta de series nuevas»** (debajo de la anterior, sin fijar por defecto), una serie de la que no hay ningún episodio en el gestor va a una carpeta con su nombre dentro de la que elijas: con `/ssd/SERIES`, el primer episodio de *The Bear* va a `/ssd/SERIES/The Bear` (o `Doctor Who (2005)` si lleva año), y los siguientes ya la encuentran ahí.
  <!-- dockerhub:skip -->
  - Solo saca series de la carpeta de descargas por defecto o de la automática. Si hay dudas sobre dónde está la serie, o el gestor no responde al buscarla, se pregunta como siempre.
  - Un torrent con nombre de serie pero sin vídeo dentro, como una banda sonora, no crea carpeta.
  - Un torrent que se llama solo como la serie (`Twin Peaks`) cuenta como serie si todos sus vídeos son episodios suyos (`1x01 - Twin Peaks.mkv`). Ante cualquier duda (una película dentro, extras numerados como episodios, otro nombre) se queda donde iba a ir.
  - Si el gestor no puede crear la carpeta (en Download Station hace falta permiso de File Station), el torrent se descarga donde iba a ir y el mensaje lo explica.
  - Al elegirla, el bot marca con ✨ las carpetas donde ya tienes tus series, y avisa si eliges la de una serie concreta o la carpeta donde se descarga todo.
  - Si borras del gestor los torrents de una serie que ya tienes en disco, el bot no puede saber que existe: la carpeta que crea lleva el nombre que saca del torrent, así que conviene que coincida con el de la tuya.
  <!-- /dockerhub:skip -->

<!-- dockerhub:skip -->
Si guardas las temporadas en subcarpetas (`Mad Men/Season 01`), un episodio de la temporada siguiente se propone en `Mad Men/Season 02` con el mismo formato, aunque esa carpeta aún no exista. La carpeta de descargas por defecto y la de la descarga automática nunca se proponen, salvo que lleven el nombre de la serie. Un torrent de qBittorrent en gestión automática no se toca: la carpeta la decide su categoría.
<!-- /dockerhub:skip -->

## Mover automático

<!-- dockerhub:skip -->
![Ajustes del mover, y el aviso de lo que ha movido](assets/mover-es.png)
<!-- /dockerhub:skip -->

Pensado para quien descarga en un disco rápido y pequeño (un SSD, una caché) y guarda a la larga en otro grande con las mismas carpetas, como hace el *mover* de UnRAID. Se configura en `/settings` → 🚚 Mover automático y está desactivado por defecto:

- **Origen** y **destino**: dos carpetas tal como las ve el gestor de torrents, en discos distintos. Cada torrent va a la misma subcarpeta que tenía: con origen `/ssd` y destino `/media`, lo que está en `/ssd/PELICULAS` va a `/media/PELICULAS`.
- **Empezar con menos de**: mientras al origen le quede más espacio libre que este, no se mueve nada.
- **Parar al llegar a**: cuando toca mover, se mueven torrents hasta que el origen tenga este espacio libre, y ni uno más.
- **Días terminados**: solo se mueven los torrents que terminaron de descargarse hace al menos estos días, empezando por los más antiguos. Siguen compartiendo desde el destino.

El bot lo comprueba cada cinco minutos. Cuando mueve algo manda un aviso con la lista, y ese mismo mensaje cambia cuando los torrents están de verdad en el destino. 👀 **Ver qué se movería** enseña qué torrents irían ahora mismo y a qué carpeta, y desde ahí se puede lanzar a mano sin esperar al mínimo.

<!-- dockerhub:only
Qué hace cuando algo no cuadra (no cabe, mismo disco, errores del gestor...): detalles en [GitHub](https://github.com/dgongut/torrent-controller-bot#mover-automático).
-->
<!-- dockerhub:skip -->
Está hecho para no sorprender:

- Si no hay nada que se pueda mover, lo dice una vez y explica por qué (torrents demasiado recientes, sin terminar...).
- Si lo que hay que mover no cabe en el destino, o el origen y el destino están en el mismo disco, no mueve nada y avisa.
- Si el gestor no consigue mover algo (permisos, espacio), lo cuenta con el motivo y **se desactiva solo**, en vez de repetir el error cada cinco minutos. Lo mismo si después de mover el origen no ha ganado espacio.
- Los torrents que comparten los mismos datos (el mismo nombre en la misma carpeta, como deja el *cross-seeding*) se mueven siempre juntos.
- No se tocan los torrents sin terminar, en comprobación o con error en sus datos (un tracker que no responde no cuenta), ni los de qBittorrent en gestión automática, cuya carpeta la decide su categoría.
<!-- /dockerhub:skip -->

Transmission no responde a nada mientras mueve datos entre discos: durante un movimiento grande el bot dará error de conexión hasta que termine, y el aviso del mover se actualiza entonces. Lo que envíes mientras tanto queda en cola y se añade cuando termine.

El espacio libre se le pregunta al gestor, así que el bot no necesita tener montados los discos. Un qBittorrent reciente (5.3) lo dice de cualquier carpeta; uno antiguo solo de su carpeta de descargas por defecto: con él, el origen tiene que ser esa carpeta o estar dentro de ella, y la pantalla lo avisa si no es así.

## Qué puede hacer el bot con cada gestor

La arquitectura del bot es agnóstica al gestor, pero sus APIs no ofrecen las mismas operaciones. El bot **oculta los botones** de lo que el gestor configurado no sabe hacer, así que no verás opciones que fueran a fallar.

| | Transmission | qBittorrent | Deluge | Download Station |
|:---|:---:|:---:|:---:|:---:|
| Añadir por magnet o `.torrent` | ✅ | ✅ | ✅ | ✅ |
| Pausar y reanudar | ✅ | ✅ | ✅ | ✅ |
| Listados, búsqueda y filtros | ✅ | ✅ | ✅ | ✅ |
| Filtrar por tracker | ✅ | ✅ | ✅ | ✅ |
| Acciones masivas | ✅ | ✅ | ✅ | ✅ |
| Notificaciones de completado, error y añadidos externos | ✅ | ✅ | ✅ | ✅ |
| Mover los datos a otra carpeta | ✅ | ✅ | ✅ | ✅ |
| Borrar el torrent con sus datos | ✅ | ✅ | ✅ | ✅ |
| Espacio libre y aviso de disco | ✅ | ✅ | ✅ | ✅ |
| Estadísticas de transferencia, de la sesión y desde siempre | ✅ | ✅ | ⚠️ ⁹ | ❌ ⁹ |
| Límites de velocidad | ✅ | ✅ | ✅ | ✅ |
| Velocidad alternativa (modo tortuga) | ✅ | ✅ | ❌ ¹ | ❌ ¹ |
| Límite de ratio, por torrent y del gestor | ✅ | ✅ | ✅ ⁵ | ❌ ⁶ |
| Quitar del gestor al llegar a su límite | ✅ ¹³ | ✅ ¹³ | ✅ ¹³ | ❌ ⁶ |
| Límite de velocidad por torrent | ✅ | ✅ | ✅ | ❌ ⁶ |
| Límites por tracker | ✅ | ✅ ⁸ | ✅ ⁸ | ❌ ⁶ |
| Reanunciar al tracker | ✅ | ✅ | ✅ | ❌ ⁷ |
| Verificar los datos | ✅ | ✅ | ✅ | ❌ ² |
| Renombrado inteligente, manual y automático | ✅ | ✅ | ✅ | ❌ ³ |
| Categorías | ❌ ⁴ | ✅ | ❌ ⁴ | ❌ ⁴ |
| Ordenar los listados | ✅ | ✅ | ✅ | ✅ ¹⁰ |
| Elegir los archivos a descargar y su prioridad | ✅ | ✅ ¹¹ | ✅ | ✅ ¹² |

<!-- dockerhub:only
Las notas numeradas de la tabla están explicadas en [GitHub](https://github.com/dgongut/torrent-controller-bot#qué-puede-hacer-el-bot-con-cada-gestor).
-->
<!-- dockerhub:skip -->
¹ Ni Deluge ni Download Station tienen modo de velocidad alternativa. Los límites de velocidad normales sí funcionan en ambos.

² Download Station no expone ninguna forma de volver a verificar los datos de una tarea.

⁴ Las categorías son un concepto de qBittorrent: cada una lleva asociada una carpeta, y un torrent en **gestión automática** (*Automatic Torrent Management*) saca su carpeta de su categoría, de modo que cambiársela mueve los ficheros. Por eso el bot no ofrece las dos cosas a la vez: en un torrent auto-gestionado el botón de mover se sustituye por el de categoría, y mover a mano queda disponible dentro de esa pantalla avisando de que el torrent pasa a modo manual. En las acciones con todos de un listado están las dos, «Mover todos» y «Categoría de todos», y la pantalla dice cuántos torrents moverá el gestor al cambiarles la categoría. Transmission y Deluge tienen etiquetas, pero son etiquetas sueltas sin carpeta asociada (en Deluge hace falta además el plugin Label), así que el bot no las usa.

³ La API de Download Station no tiene ningún campo para el nombre de una tarea ni de los ficheros que contiene: lo único editable de una tarea es su destino. Se puede renombrar en disco con File Station, pero entonces la tarea deja de encontrar sus ficheros y se rompe en la siguiente verificación de DSM (un reinicio del NAS, del paquete, o una pausa y reanudación), así que el bot no lo hace. Es la misma limitación que tiene la propia interfaz de DSM, donde tampoco se puede renombrar una descarga.

⁵ Deluge no tiene torrents que «sigan» el ajuste global: lo copia en cada torrent al añadirlo. Elegir «El del gestor» vuelve a copiar el ajuste global actual en ese torrent, y cambiar el ratio del gestor desde los ajustes solo afecta a los torrents que se añadan después.

⁶ Download Station solo tiene ratio y límites de velocidad globales en sus ajustes; su API no permite cambiarlos para una tarea concreta.

⁷ La API de Download Station no tiene ninguna forma de pedir pares al tracker a demanda.

⁸ En su lista de torrents, qBittorrent y Deluge solo dicen el tracker con el que está trabajando cada uno (Deluge, además, por su dominio: `tracker.ejemplo.org` sale como `ejemplo.org`). Un torrent recién añadido recibe los límites de su tracker en cuanto lo anuncia por primera vez, y uno con varios trackers, según el que esté usando en ese momento.

⁹ Transmission y qBittorrent llevan la cuenta de lo bajado y subido, tanto de la sesión como en total. Deluge solo cuenta lo de la sesión, desde que arrancó el demonio, y la API de Download Station no da estas cifras.

¹⁰ Download Station no dice cuándo fue la última actividad de una tarea, así que con él no se puede ordenar por eso.

¹¹ qBittorrent no tiene prioridad baja: un archivo se descarga con prioridad normal o alta, o no se descarga.

¹² Hace falta DSM 7. Download Station sigue contando en el tamaño de una tarea los archivos que no se descargan.

¹³ El bot quita el torrent cuando el gestor lo para por uno de sus límites, nunca cuando lo pausas tú. qBittorrent tiene límite de ratio y de tiempo compartiendo, que se configura en el propio gestor; Transmission y Deluge, solo de ratio.
<!-- /dockerhub:skip -->

## Download Station de Synology

Para usar Download Station (`TORRENT_CLIENT=download_station`) el bot se conecta a la API web de DSM con un usuario del NAS, el mismo tipo de cuenta con la que entras a DSM. Lo recomendable es **crear un usuario dedicado al bot**:

1. En DSM, ve a `Panel de control` → `Usuario y grupo` → `Crear`.
2. Ponle una contraseña y **no le actives la verificación en dos pasos**: la API de login la rechaza sin código TOTP y el bot no podrá arrancar.
3. En los permisos de aplicaciones, dale acceso a **Download Station** y a **File Station**. File Station se usa para mover datos, borrarlos, crear carpetas de destino que aún no existen y consultar el espacio libre, cosas que la API de Download Station no sabe hacer.
4. No hace falta que sea administrador ni que tenga acceso de escritura a más carpetas compartidas que las de descarga.

Esos datos van en `TORRENT_CLIENT_USER` y `TORRENT_CLIENT_PASSWORD`. El puerto es el de DSM: 5000 en http o 5001 en https (si usas 5001 pon `TORRENT_CLIENT_PROTOCOL=https`).

> [!NOTE]
> Las rutas de descarga de Download Station son relativas a la carpeta compartida, no absolutas: se escriben `Downloads` o `video/pelis`, no `/volume1/Downloads`. El bot crea la carpeta que le escribas si aún no existe, salvo que sea una carpeta compartida, que solo puede crearse desde DSM.

> [!NOTE]
> El bot lista **todas** las tareas de Download Station, también las descargas HTTP o FTP que hayas añadido desde DSM. Con esas, Download Station considera la descarga cerrada en cuanto termina y ya no permite cambiarle el destino: si intentas moverla, el bot te lo dice y no toca los ficheros.

> [!NOTE]
> Mover un torrent que está compartiendo lo deja unos segundos en espera y con una verificación rápida antes de volver a compartir. Es el comportamiento normal de DSM al cambiarle el destino, no un error.

## Configuración en las variables del Docker Compose

| CLAVE  | OBLIGATORIO | VALOR |
|:------------- |:---------------:| :-------------|
|TELEGRAM_TOKEN |✅| Token del bot |
|TELEGRAM_ADMIN |✅| ChatId del administrador (se puede obtener hablándole al bot [Rose](https://t.me/MissRose_bot) escribiendo /id). Admite múltiples administradores separados por comas. Por ejemplo 12345,54431,55944 |
|TELEGRAM_GROUP |❌| ChatId del grupo. Si este bot va a formar parte de un grupo, es necesario especificar el chatId de dicho grupo. Es necesario que el bot sea administrador del grupo |
|TELEGRAM_THREAD |❌| Thread del tema dentro de un supergrupo; valor numérico (2,3,4..). Por defecto 1. Se utiliza en conjunción con la variable TELEGRAM_GROUP |
|TZ |✅| Timezone (Por ejemplo Europe/Madrid) |
|LANGUAGE |❌| Idioma, puede ser ES / EN. Por defecto ES (Spanish) |
|TORRENT_CLIENT |❌| Gestor de torrents: `transmission`, `qbittorrent`, `deluge` o `download_station`. Por defecto transmission |
|TORRENT_CLIENT_HOST |✅| Host o IP donde está el gestor de torrents |
|TORRENT_CLIENT_PORT |❌| Puerto del gestor de torrents. Por defecto 9091 (Transmission), 8080 (qBittorrent), 8112 (Deluge Web UI) o 5000/5001 (DSM de Synology) |
|TORRENT_CLIENT_USER |❌| Usuario del gestor de torrents, si tiene autenticación |
|TORRENT_CLIENT_PASSWORD |❌| Contraseña del gestor de torrents, si tiene autenticación |
|TORRENT_CLIENT_PROTOCOL |❌| Protocolo de conexión, http o https. Por defecto http |
|TORRENT_CLIENT_RPC_PATH |❌| Ruta del RPC. Por defecto /transmission/rpc (Transmission) o /webapi (Synology) |
|TORRENTS_PER_PAGE |❌| Número de torrents por página en los listados, entre 1 y 90. Por defecto 10 |
|TELEMETRY |❌| `false` para desactivar las [estadísticas anónimas](#estadísticas-anónimas) sin pasar por `/settings`. Lo normal es desactivarlas desde `/settings`; esto es para quien prefiera dejarlo fijado en el compose |

## Ejemplo de Docker-Compose para su ejecución normal

```yaml
services:
    torrent-controller-bot:
        environment:
            - TELEGRAM_TOKEN=
            - TELEGRAM_ADMIN=
            - TZ=Europe/Madrid
            - TORRENT_CLIENT=transmission
            - TORRENT_CLIENT_HOST=
            #- TELEGRAM_GROUP=
            #- TELEGRAM_THREAD=1
            #- LANGUAGE=ES
            #- TORRENT_CLIENT_PORT=9091
            #- TORRENT_CLIENT_USER=
            #- TORRENT_CLIENT_PASSWORD=
        image: dgongut/torrent-controller-bot:latest
        container_name: torrent-controller-bot
        restart: always
        tty: true
        volumes:
            - /ruta/de/tu/eleccion:/config # Ajustes persistentes del bot
```

## Estadísticas anónimas

Desde la 1.7.0 el bot envía una vez al día unas cifras anónimas para saber cuánta gente lo usa, con qué gestor de torrents y qué funciones se usan más. Así sé dónde poner el esfuerzo. Las estadísticas son públicas: [stats.dgongut.com/torrent-controller-bot](https://stats.dgongut.com/torrent-controller-bot).

**Qué se envía:** el gestor y su versión principal, cuántos torrents gestiona, qué ajustes están activados, la versión del bot, la arquitectura, cuántas veces al día se ha usado cada comando y cada botón, y cómo le llegan los torrents (fichero, magnet o URL). La lista completa, campo a campo, está en [la página de privacidad](https://stats.dgongut.com/torrent-controller-bot/privacy). El servidor descarta cualquier dato que no esté en ella. Desde `/settings` → *Estadísticas anónimas* → *Ver qué se envía* puedes ver exactamente lo que saldría en el siguiente envío.

**Qué no se envía nunca:** nombres de torrents, rutas, categorías, trackers, direcciones del gestor, IDs de Telegram ni nada de lo que escribes. Tu IP no se guarda.

**Cómo se desactiva:** desde `/settings` → *Estadísticas anónimas*, o con `TELEMETRY=false`. Al desactivarlas se borra también el identificador de la instalación.

Están activadas por defecto. Nada se envía hasta que el bot lleva al menos 10 minutos en marcha. Tampoco se envía si `/config` no está en un volumen, porque sin él cada vez que se recreara el contenedor contaría como una instalación nueva.

<!-- dockerhub:skip -->
## De dónde sale la imagen

La imagen de Docker Hub no se construye en el ordenador de nadie: la construye GitHub Actions al publicar el tag de cada versión, con el código de ese tag, y el registro de la construcción es público ([Actions](https://github.com/dgongut/torrent-controller-bot/actions/workflows/docker-image.yml)). Cada imagen lleva además una atestación firmada que dice qué workflow, de qué repositorio y desde qué commit la construyó. Se puede comprobar con la [CLI de GitHub](https://cli.github.com/):

```
gh attestation verify oci://docker.io/dgongut/torrent-controller-bot:1.17.0 --owner dgongut
```

Así se construyen las versiones desde la 1.17.0; las anteriores se subieron a mano.
<!-- /dockerhub:skip -->

## Anotaciones
> [!NOTE]
> El bot no necesita acceso a los ficheros descargados: se comunica con el gestor de torrents únicamente por RPC. El único volumen que hay que mapear es `/config`, donde el bot guarda sus ajustes para que persistan entre reinicios.

> [!NOTE]
> Si Transmission corre en la misma máquina que el bot pero fuera de Docker, usa `host.docker.internal` como `TORRENT_CLIENT_HOST` (en Linux añade `extra_hosts: ["host.docker.internal:host-gateway"]`).

<!-- dockerhub:skip -->
---
## Solo para desarrolladores

### Ejecución con código local

Para su ejecución en local y probar nuevos cambios de código, se necesita renombrar el fichero `.env.example` a `.env` con los valores necesarios para su ejecución.
Es necesario establecer un `TELEGRAM_TOKEN` y un `TELEGRAM_ADMIN` correctos y diferentes al de la ejecución normal.

La estructura de carpetas debe quedar:

```
torrent-controller-bot/
    ├── .env
    ├── .gitignore
    ├── LICENSE
    ├── requirements.txt
    ├── README.md
    ├── bot_settings.py
    ├── config.py
    ├── logger.py
    ├── message_queue.py
    ├── torrent-controller-bot.py
    ├── Dockerfile_local
    ├── docker-compose.yaml
    ├── dev
    │   └── readme_images.sh  # vuelve a dibujar las imágenes de este README
    ├── torrent_clients
    │   ├── __init__.py
    │   ├── base.py
    │   ├── deluge_client.py
    │   ├── factory.py
    │   ├── qbittorrent_client.py
    │   ├── synology_client.py
    │   └── transmission_client.py
    └── locale
        ├── en.json
        └── es.json
```

Para levantarlo habría que ejecutar en esa ruta: `docker compose -f docker-compose.yaml up -d --build --force-recreate` utilizando el `Dockerfile_local`.

También puede ejecutarse directamente con Python:

```bash
pip install -r requirements.txt
set -a && source .env && set +a
LOCALE_PATH=./locale python3 torrent-controller-bot.py
```
<!-- /dockerhub:skip -->
