# Feedback para la 3.0

Recogido tras la noche del 24-25 de diciembre de 2026. Marcar cada casilla al terminarla y probarla.

## 1. Abandonar una canción no penaliza
- [x] Si quedan notas puntuables al salir, no cuenta para nada: ni rachas, ni corona, ni logros (desafinado, etc.), ni récords, ni victorias de la noche.
- [x] La corona y la racha anteriores se quedan como estaban.
- [x] Un final sin notas puntuables (un coro) no se considera abandono.

Hecho el 25-12 (`ScreenSing.LeftEarly`), instalado y probado con puntuaciones simuladas: canción completa, abandonada y dejada en el coro final. Sin probar: popurrís.

## 2. Cancionero: victorias de la noche
- [x] En los logros, además de la mejor racha: «Hoy: 3 victorias».
- Los empates cuentan para todos los ganadores; 0 puntos y abandonos, no.

## 3. Puntuación final: quién ha ganado
- [x] Corona y/o efecto de nota dorada en el ganador.
- [x] Empates: todos los empatados.
- [x] Nadie con 0 puntos ni en canciones abandonadas.

## 4. Marcadores durante la canción
- [x] Nombre del cantante en su marcador.
- [x] Efecto de nota dorada en quien va liderando, o en varios si empatan; nadie si todos tienen 0.

## 5. Gestos con permisos
Hecho el 25-12 y probado en una copia aislada con golpes simulados; instalado el 25-12. Sustituye al modo provisional `Enabled=Mics`, que equivale a: siguiente petición para todos y lo demás para nadie.

- [x] Con los gestos activados, cada acción con Nadie / Solo admin / Todos:
  - [x] Navegación (1 golpe: entrar en la opción seleccionada)
  - [x] Siguiente petición
  - [x] Pausar/reanudar
  - [x] Abandonar canción
- [x] Es admin quien ha entrado en la sección admin desde su móvil.
- [x] Al entrar se le activa solo el candado del micro.
- [x] Conserva el privilegio al soltar el micro y coger otro con gestos.
- [x] Sin permiso, el icono del micro se ilumina igual y muestra el «xN».

Decidido:
- 3 golpes en la selección (cantar la canción) va con Navegación.
- 2 golpes (decir el nombre): siempre para todos.
- Cancelar un abandono va con Abandonar canción: solo cancela quien tiene ese permiso.
- Cualquier serie de 4 o más golpes sigue siendo abandonar o cancelar, sin máximo: contar justo 4 o 5 es difícil de hacer y de recordar.
- El admin se reconoce por su apodo en el micro. Lo sigue siendo tras reiniciar el juego, hasta que se cambia el PIN o se le quita en la página de admin.
- [ ] Probar con micros reales.

## 6. Audio del cancionero en iPhone
- [ ] «Escuchar» suena en iPhone.

Comprobado el 2026-12-30 con un iPhone 17 (iOS 27.3.1, Safari): si el sonido se activa después del toque, el audio se para o empieza desde el principio. Con sonido desde el toque funciona. Corregido así en `app.js` para iPhone y iPad; instalado el 2026-12-30; falta probar el cancionero en un iPhone.

## 7. Micros inalámbricos de SingStar
- [x] Medir retraso, volumen y cortes frente a los de cable.
- [x] Ajustar el volumen según lo medido.
- [ ] Comprobarlo en la próxima fiesta.

Datos de la noche (22 canciones completas, 5 micros; 1 y 2 inalámbricos, 3 Logitech, 4 y 5 SingStar con cable):

| Micro | Victorias |
|---|---|
| 1 (inalámbrico) | 2 |
| 2 (inalámbrico) | 0 |
| 3 | 7 |
| 4 | 8 |
| 5 | 5 |

Casi siempre cantó la misma persona en cada micro, así que esto no separa micro y cantante.

Prueba sin tocar nada para la próxima partida: intercambiar cantantes entre un inalámbrico y uno de cable durante varias canciones, con pilas nuevas. Si los puntos bajan con el micro y no con la persona, es el micro.

Hipótesis:
- Retraso de radio: `MicDelay` (140 ms) es común a todos los micros. Simulado con la voz original de 34 canciones en Medio, un retraso extra cuesta de media 149 puntos con 40 ms, 604 con 80, 882 con 100 y 1594 con 150.
- Volumen: el umbral (10 %) y la amplificación también son comunes; una señal más floja pierde los pasajes suaves.
- Cortes de radio o pilas: en las dos primeras canciones los inalámbricos sacaron 7600-8100 puntos y luego bajaron. No encaja con un retraso grande y constante.

Medido el 30-12, con los micros juntos:
- Retraso: los inalámbricos llegan 27-28 ms después que los de cable, siempre igual. No hay cortes.
- Volumen: el inalámbrico puede llegar unos 9 dB más flojo. Decidido: +12 dB para él en «Configuración de Audio MIDI» del Mac (va con el puerto USB) y «Potenciar micrófono» a +6 dB en el juego; umbral al 10 %.
- [x] Abrir siempre los micros con la latencia baja: tras entrar en Opciones, el juego podía recibir la voz a trozos de 85 ms.
- [x] Pantalla para medir los retrasos (Opciones » Juego » «Medir los retrasos con golpes en el micro»). Para el sonido, lo más exacto es dejar el micro junto a un altavoz con el volumen alto, sin tocarlo: 118-124 ms los de cable y 152 los inalámbricos en el portátil. A mano la gente se adelanta unos 40 ms.
- Retraso del micrófono recomendado en el portátil: 180 ms, entre los dos tipos de micro.
- [ ] Repetir la medida en la fiesta, con la TV y el equipo de sonido conectados.

## 8. Dificultad de las canciones
- [x] 1, 2 o 3 estrellas por canción, calculadas a partir de las notas.
- [x] Teclas 1, 2 y 3 en la selección: canción aleatoria de esa dificultad dentro del filtro actual.
- [x] Cancionero: filtro por estrellas y estrellas en la información de la canción.
- [x] Por valorar: estrellas en la carátula del listado.
- [x] Corregir a mano las estrellas de una canción (decidido: sí); lo corregido manda sobre el cálculo.

Hecho el 25-12 en `UDifficulty.pas`, probado en una copia aislada e instalado. Coincide con el prototipo en 1208 de 1210 canciones; las otras dos son las medidas con la voz.
- 1, 2 y 3: canción aleatoria de esa dificultad; en la lista de categorías, entre todas. No repite hasta agotarlas.
- Mayúsculas + 1, 2 o 3: corregir a mano la canción seleccionada. Mayúsculas + 0: volver al cálculo.
- Cancionero: filtro, estrellas en carátula y ficha. En la ficha, un admin las cambia tocándolas.
- Las correcciones se guardan en la columna `Stars` de `us_songs`.
- [x] Puestas a mano: «La salvación» (1) y «Vivir así es morir de amor» (3).

Antes no existía: la dificultad del juego es la del jugador (Fácil/Medio/Difícil), no la de la canción. Las teclas 1-3 usan los comodines, que son del modo fiesta.

Prototipo (`generator-lab/dificultad.py`, 1210 ficheros). Reparto: 40 % con 1 estrella, 35 % con 2 y 25 % con 3. De 9 puntos posibles, 6,5 dependen de las notas altas:
- 3: tiempo cantado en Re#4 o más (tono 15 del chart; máximo con el 40 % de la canción).
- 2: tiempo en Fa4 o más (tono 17; máximo con el 20 %).
- 1,5: notas altas mantenidas.
- 2,5: notas largas en general, cuánto se canta sin descanso y rango.

Una sílaba mantenida se mide con sus «~».

Resultado (confirmado por quien las ha cantado en los casos marcados con *):
- 3 estrellas: «Como yo te amo»*, «Vivir así es morir de amor»*, «Yo soy aquél», 11 de las 12 de Camilo Sesto, «Libre».
- 2 estrellas: «Mi gran noche», «Y viva España», «Qué vida tan dura»*, casi todas las de Arde Bogotá.
- 1 estrella: «El imperio contraataca»*, «La salvación»*, «Cowboys de la A3», «Cariño», «Y nos dieron las diez».

Límite: muchos charts están escritos en otra octava, o la mezclan. Suponerla por el artista falla: «La salvación» subía a 3 y «Vivir así es morir de amor» se quedaba en 2 (el chart dice 7 % de notas altas; la voz, 65 % en el fragmento medido).
- Decidido el 25-12: por ahora, las estrellas salen de los charts, más las canciones ya medidas y las corregidas a mano.
- [x] Medir la voz real de toda la biblioteca (30-12): 1210 ficheros. Por ser de mujer o de niño, una voz aguda no es más difícil: para ellas lo alto empieza 6 semitonos más arriba. Las infantiles y los villancicos pueden bajar, pero no subir.
- Las estrellas medidas van en `game/resources/stars.txt` (1102 canciones). Las demás, y las 59 de medida dudosa, salen del chart. Lo puesto a mano manda.
- Medidas ya: «In the army now» y «Pacto entre caballeros» sí se cantan en la octava aguda.

Mide el esfuerzo de cantar, no los puntos que se sacan: apenas se relaciona con vuestras puntuaciones (0,10).

## 9. Repaso de «En la boca del lobo»
- [x] Dividir los versos muy largos: 0:46 (51 caracteres), 1:01 (46), 1:54 (47), 2:08 (58) y el «lo-lo-lo» de 2:56 (9 s).
- [x] Corregidas 9 notas con el tono equivocado (casi todas a un tercio de la frecuencia real, un error del medidor de tono) y quitada una nota sobre silencio. Copia en `generator-lab/backup-2026-12-25-boca`.
- [ ] Confirmar al cantarla que ese era el fallo.
- [ ] Generador: detectar ese error de tono en las demás canciones, comprobando los armónicos.

## 10. Gesto de atrás en el Cancionero
- [x] Atrás (deslizar desde el borde o el botón del móvil) cierra la ficha u otra ventana abierta en vez de salir. Desde Logros y En cola vuelve a Canciones. Probado en el navegador del Mac.
- [x] Instalado el 25-12.
- [x] Probado en un móvil.

## 11. Micros liberados que vuelven asignados
- [x] El nombre de cada micro se guarda al cogerlo o soltarlo; antes solo se guardaba desde la pantalla de nombres y al reabrir el juego volvían los antiguos. Reproducido y corregido en una copia aislada el 25-12.
- [x] Instalado el 25-12.

## 12. Línea naranja del editor
- [x] La voz sin nota debajo se dibuja en la octava del resto de la línea; antes saltaba una octava al apartar su nota. Probado con «La boca del lobo» en una copia aislada el 25-12.
- [x] Los rótulos de volumen del editor ya caben en su hueco.
- [x] Instalado el 25-12.
