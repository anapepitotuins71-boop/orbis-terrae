# Motores de búsqueda: lista, qué se añadió y qué se midió (2026-12-28)

La lista completa vive en `skills/orbis-terrae/data/engines.json` (80 motores). Desde la skill:

```bash
uv run scripts/engines.py list                 # todos, por necesidad
uv run scripts/engines.py list --need when     # los que dicen la fecha y la hora
uv run scripts/engines.py links --at 42.8806,-8.5446 --time 2024-06-06T18:30 --tz Europe/Madrid     # abiertos en ese punto y esa hora
```

**Cómo leer la columna «Acceso»**: *automático* = la skill lo consulta sola, sin clave. *Local* = se calcula en el propio equipo. *Clave* = automático cuando se pone una clave gratuita. *Navegador* = se abre con un enlace y se mira a mano. *Cuenta* y *pago*, lo que dicen.
**(ya estaba)** = la skill lo usaba antes.

## A qué hora se tomó: sombras

| Motor | Para qué | Acceso |
|---|---|---|
| **ShadeMap** (el que propusiste) | Sombras de edificios, árboles y montañas a cualquier fecha y hora | Navegador, con enlace directo al punto y al instante |
| **`shade.py`** (nuevo, propio) | Lo mismo, y al revés: qué horas dejan estos puntos al sol y aquellos a la sombra | Local (edificios de OpenStreetMap) |
| `sun.py` (ya estaba) | Hora por el largo y la dirección de una sombra | Local |
| SunCalc.org | Sol y largo de sombra sobre el mapa | Navegador, enlace directo |
| Photo Ephemeris | Sol y luna con el relieve delante: amaneceres, ocasos, salidas de luna | Navegador, enlace directo |
| Shadowmap | Sombras en 3D (gratis solo la fecha de hoy) | Cuenta, enlace directo |
| Bellingcat ShadowFinder y ShadowFinder-Web | En qué lugares del mundo una sombra mide eso a esa hora | Local o navegador (`sun.py locate` hace el mismo cálculo) |
| Sundial (sunpathmap) | Sol y sombra sobre edificios en 3D | Navegador |
| GeoDataViewer | Sombras de edificios en 3D, alturas aproximadas | Navegador |
| JveuxDuSoleil | Sol y sombra en calles y terrazas | Navegador |
| Septima Skyggekort | Sombras de todos los edificios de Dinamarca | Navegador |
| SunEarthTools | Posición del sol y carta solar, para comprobar por otra vía | Navegador |
| Skywitness | Programa abierto que cruza sol, luna y tiempo (no se probó) | Local |

## A qué hora se tomó: noche, tiempo, mareas y tráfico

| Motor | Para qué | Acceso |
|---|---|---|
| **`moon.py`** (nuevo, propio) | Fechas y horas que encajan con la fase, altura y lado iluminado de la luna | Local |
| MoonCalc | Dirección y altura de la luna en el mapa | Navegador |
| Stellarium Web | Estrellas y planetas: dirección y hora de una foto nocturna | Navegador |
| timeanddate.com | Amanecer, ocaso, fases de la luna, cambios de hora | Navegador |
| **Open-Meteo** | Nubes, lluvia, nieve y temperatura hora a hora desde 1940 | Automático (`engines.py weather`) |
| **NASA, imagen diaria** | Nubes, niebla, humo y nieve de ese día, desde 2000 | Automático (`engines.py day`) |
| Weather Underground | Lo que midieron las estaciones ese día | Navegador |
| Open-Meteo Marine, NOAA Tides, TidesAtlas | Marea: cuánta playa o muelle está seco | Navegador |
| ADS-B Exchange, Flightradar24 | Qué avión pasaba y a qué hora | Navegador / cuenta |
| MarineTraffic | Barcos: puerto y días | Navegador, enlace directo |
| Windy | Webcams en el mapa | Navegador, enlace directo |

## Fecha: satélite por días y fotos antiguas

| Motor | Para qué | Acceso |
|---|---|---|
| **Sentinel-2 (Earth Search)** | Una imagen cada ~5 días desde 2015: nieve, riadas, cosechas, obras | Automático (`engines.py scenes`) |
| Copernicus Browser | Las mismas imágenes, para mirarlas | Navegador, enlace directo |
| Esri Wayback | ~200 fechas desde 2014 con detalle de casa | Navegador, enlace directo |
| NASA Worldview | La Tierra entera cada día | Navegador |
| Google Earth Pro | La línea de tiempo más larga, y relieve en 3D | Navegador |
| USGS EarthExplorer, Historic Aerials, Historic England | Fotos aéreas antiguas (EE. UU. e Inglaterra) | Cuenta / pago / navegador |

## Búsqueda por foto y por palabras

| Motor | Para qué | Acceso |
|---|---|---|
| Yandex por foto (ya estaba) | Edificios y calles fuera de China | Automático |
| Baidu por foto (ya estaba) | China | Automático |
| Google Lens (ya estaba) | El índice más grande | Navegador |
| Bing Visual Search | Segunda opinión | Navegador |
| TinEye | La copia más antigua de la foto | Navegador |
| Lenso.ai | Tiene búsqueda de lugares | Pago |
| **Yandex Images por palabras** | Fotos de una escena descrita, fuera de China | Automático (`revimg.py --text-engines yandeximg`) |
| **Bing Images por palabras** | Igual, con título y página | Automático (`bingimg`) |
| Baidu y Sogou Images (ya estaba) | Igual, en China | Automático |

## Inteligencia artificial que propone un lugar

| Motor | Para qué | Acceso |
|---|---|---|
| **GeoCLIP** (`aigeo.py`) | Países y zonas a comprobar cuando no hay nada que leer. La foto no sale del equipo | Local |
| Picarta, GeoSeer, GeoInfer | Propuesta con coordenadas; más o menos una búsqueda gratis | Pago |
| GeoLocator | Demo sin cuenta, unas 10 fotos al día | Navegador |
| Raven (antes GeoSpy) | Ya no está abierto al público | Cerrado |

## Fotos de calle y del lugar

| Motor | Para qué | Acceso |
|---|---|---|
| Google Street View (ya estaba) | El principal, con capturas antiguas | Automático |
| Baidu Panorama (ya estaba) | China | Automático |
| **Panoramax** | Calle en abierto, con rumbo y hora exacta; sobre todo Francia | Automático (`engines.py photos`) |
| **Wikimedia Commons por posición** | Fotos con coordenadas alrededor de un punto | Automático |
| **PastVu** | Fotos antiguas con año y dirección | Automático |
| **Mapillary** | Caminos y países que Google no cubre | Clave gratuita `MAPILLARY_TOKEN` |
| **Flickr por posición** | Fotos de viajeros con fecha | Clave gratuita `FLICKR_API_KEY` |
| KartaView, Yandex Panoramas, Apple Look Around, Kakao Roadview, Mapy.com | Otras calles: Rusia y Asia central, Corea, Chequia… | Navegador |
| Geograph | Una foto de casi cada km² de Gran Bretaña | Navegador |

## Mapas, relieve y referencias

| Motor | Para qué | Acceso |
|---|---|---|
| Google, Esri y PNOA satélite (ya estaban) | Imagen actual | Automático |
| Bing Maps, F4map 3D | Otra imagen, vista oblicua, edificios en 3D | Navegador, enlace directo |
| Overpass / OpenStreetMap (ya estaba) | Sitios donde coinciden varias cosas | Automático |
| Bellingcat OSM Search, SPOT (Deutsche Welle) | Lo mismo con botones, o con una frase | Cuenta / navegador |
| Wikimapia, OpenInfraMap | Nombres de fábricas y ruinas; torres y líneas eléctricas | Navegador, enlace directo |
| PeakFinder, PeakVisor, OpenTopoMap | Nombres de montañas y perfiles | Navegador, enlace directo |
| GeoHints, Plonk It, GeoTips, Bellingcat Toolkit | Fichas de señales, postes y matrículas por país | Navegador |

## Qué se midió

**GeoCLIP.** 30 vistas de Street View en 30 localidades de 30 regiones del mundo, sitios corrientes elegidos antes de ver ningún resultado:

| | aciertos de 30 |
|---|---|
| País correcto el primero | 23 |
| País correcto entre los tres primeros | 30 |
| Zona a menos de 200 km | 10 |
| Zona a menos de 25 km | 1 |

Sirve para saber qué países probar, no para dar un punto. Cuando la foto entera y sus recortes apuntan a sitios a más de 1.000 km, el primer país acierta en 5 de 9; cuando coinciden, en 18 de 21. Son capturas de Street View, no fotos de móvil.

**Luna.** Contra la biblioteca PyEphem, 3.000 lugares y momentos al azar entre 1995 y 2029: error máximo 0,03° en posición y 0,0002 en la parte iluminada.

**Sombras de edificios.**
- Dos cálculos independientes (punto a punto y sombra dibujada) coinciden en todos los casos de una prueba al azar.
- Contra las sombras que se ven en imágenes de satélite: se probaron todas las posiciones del sol y se miró cuál explica mejor lo oscuro y lo claro. En Nueva York y Boston (Esri), con alturas reales en OSM, la mejor queda a 0,3° y 0,7° de una posición que el sol tiene de verdad allí. En una imagen de Google de Nueva York no hubo señal, y en Madrid, con tres cuartas partes de las alturas supuestas, el sol salió demasiado bajo.
- Con dos fotos reales de hora conocida (Panoramax, Estrasburgo, 6 de junio de 2023; puntos al sol y a la sombra leídos a ojo; la mitad de las alturas supuestas):

| Hora real | Ventana posible | Tramo que encaja con las alturas del mapa |
|---|---|---|
| 11:04 | 08:35–13:45 (la contiene) | 08:40–09:40 y 10:50–12:50 (la contiene) |
| 11:02 | 08:20–12:50 (la contiene) | ninguno |

Estas dos fotos **no son una prueba a ciegas**: sirvieron para corregir el programa. Antes daba 7 m a las casas sin altura (tenían cinco plantas) y suponía que todas las alturas fallaban igual; así perdía la hora real en una de las dos. Con alturas incompletas la ventana es ancha: dice «por la mañana», no «a las once». Para estrecharla hay que añadir la dirección o el largo de una sombra (`--shadow-bearing`, `--ratio`).

Después, sin tocar ya el programa, dos fotos nuevas de Nantes (Panoramax, 2025):

| Hora real | Ventana posible más larga | Otras ventanas posibles | Tramo que encaja con las alturas del mapa |
|---|---|---|---|
| 11:06 | 10:45–13:20 (la contiene) | 4 cortas, de 25 min como mucho | 12:25–12:30 (falla por 80 min) |
| 14:41 | 14:40–15:25 (la contiene, por 1 min) | ninguna | 14:45–15:10 (falla por 4 min) |

Los puntos se leyeron a ojo sabiendo la hora de la foto. Son cuatro fotos de dos ciudades: indica que funciona, no da un porcentaje de acierto. **La respuesta buena es la ventana posible entera**; el tramo que encaja solo acertó en una de cuatro.

## Fallos encontrados por el camino
- **Bing engaña a los navegadores automáticos**: para «Plaza Mayor Salamanca» dio tiburones salmón y hoteles de Delhi. La skill ya usaba Bing internacional y contaba esas páginas como resultados. Ahora las marca como «off topic» y `intake.py` las trata como búsqueda no hecha.
- **Open-Meteo rotula las horas con el desfase de hoy**, no con el de la fecha pedida: un día de verano consultado en invierno salía una hora corrido. `engines.py weather` lo corrige.

## Límites
- 38 de los 80 motores abren su portada, sin enlace directo al punto: no se pudo confirmar el formato y no se inventó.
- Mapillary y Flickr están programados según su documentación, pero sin probar: hacen falta sus claves.
- El enlace de ShadeMap se comprobó en su propio código, pero no se pudo ver el mapa dibujado (el navegador sin pantalla de la nube no lo pinta).
- Los servicios gratuitos se saturan: OpenStreetMap, Commons y Open-Meteo rechazaron consultas durante las pruebas desde la dirección compartida de la nube. La skill lo dice como «no buscado», no como «no hay nada».
