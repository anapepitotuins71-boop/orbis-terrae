# Texto de carteles: antes y después (2026-12-22)

## Qué se probó
- 66 fotos con posición conocida: capturas de Street View cerca del centro de 46 ciudades, más unas pocas de Wikimedia Commons. Ninguna es una foto de móvil.
- Las capturas se orientaron hacia donde el detector veía más texto, así que son **más fáciles que una foto cualquiera**.
- Se separaron en ajuste (número par) y reserva (impar). `places.py` se ajustó solo con las primeras; abajo están las de reserva.
- `places.py` recibió **el país correcto** en todos los casos. Acertar el país es otro problema.
- Lector viejo: el que se instala en Python 3.13 (RapidOCR 1.2.3). Los dos lectores se midieron sin Tesseract.

## País a partir del texto (66 fotos)
| | acierta | se equivoca | no dice nada | tiempo por foto |
|---|---|---|---|---|
| Lector viejo | 1 | 0 | 65 | 9 s |
| Lector nuevo | 14 (6 con un solo país) | 1 | 51 | 17 s |

En la primera pasada fueron 3 errores. Dos se corrigieron después de verlos, y la corrección que quita el tailandés falso salió de una foto de reserva (MX_31b), así que esta tabla no es del todo ciega.

## Sitio exacto con `places.py`, lectura automática sin corregir (36 fotos de reserva)
| | primer resultado a <500 m | entre los 10 primeros | "strong" (correctos) |
|---|---|---|---|
| Lector viejo | 3 | 5 | 0 |
| Lector nuevo | 5 | 8 | 2 (2) |

## Sitio exacto con los carteles leídos a ojo (25 fotos de reserva con algún nombre legible)
| | primer resultado a <500 m | entre los 10 primeros |
|---|---|---|
| `poi.py` (OSM, un nombre cada vez; vale el mejor) | 3 | 6 |
| `places.py` (todo junto) | 5 | 10 |

Los 3 "strong" de `places.py` eran correctos (a 0, 30 y 140 m). La lectura a ojo la hizo Claude sabiendo el país; dos carteles nombraban la ciudad (Murcia, Radom). `poi.py` encontró además un sitio que `places.py` no (FR_23b, un museo): conviene usar los dos.

## Qué no resuelve
- Cadenas sueltas (Sparkasse, Mondadori) y nombres muy comunes (calle Espírito Santo) dan una lista de sitios repartidos por el país.
- Negocios que no están en los datos: `places.py` devuelve otros parecidos como `lead`, a cientos de kilómetros. Un `lead` no es una respuesta.
- Son pocas fotos: las diferencias de 2 o 3 casos son orientativas.
