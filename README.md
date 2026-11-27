# Evaluación de recuperabilidad de TinyDB

Script de apoyo para evaluar qué ocurre con una base TinyDB guardada en JSON
ante fallos durante una escritura y terminaciones forzadas del proceso.

## Requisitos

- Python 3.11.9 (versión usada en las pruebas reportadas).
- TinyDB 4.9.0.
- Windows para el entorno validado. El script usa `process.kill()` para terminar
  los procesos de prueba; no se ha validado en otros sistemas operativos.

## Instalación

Desde esta carpeta, crea y activa un entorno virtual e instala la dependencia:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

## Ejecución

```powershell
python evaluacion_recuperabilidad_windows.py e1
python evaluacion_recuperabilidad_windows.py e2 --n 150
python evaluacion_recuperabilidad_windows.py e3 --n 60
```

Cada comando guarda un archivo `resultados_<comando>.json` en el directorio
actual.

- `e1`: inyecta fallos después de distintas cantidades de caracteres escritos
  para tres operaciones. Es una simulación de fallo durante la escritura, no un
  apagón real.
- `e2`: termina forzosamente un proceso que actualiza una base de 2 000
  documentos. Comprueba que la base pueda abrirse, conserve todos los
  identificadores y campos esperados, y tenga valores actualizados consistentes.
- `e3`: termina forzosamente un proceso que inserta documentos y mide cuántas
  operaciones confirmadas faltan al reabrir la base, con JSONStorage y con
  cachés de 1 000 y 10 operaciones.

Los valores de `--n` indican el número de ensayos. E2 y E3 dependen del momento
en que el sistema operativo termina el proceso, por lo que sus resultados
pueden variar entre ejecuciones. La semilla fija facilita repetir el
procedimiento, pero no garantiza la misma planificación de procesos.

## Alcance y limitaciones

El experimento compara JSONStorage con un almacenamiento de prueba que escribe
en un archivo temporal y luego lo reemplaza. Este almacenamiento es una
referencia experimental, no una solución de producción ni una garantía ante
apagones, fallos físicos o pérdida de energía. Las pruebas no evalúan
concurrencia, varios sistemas operativos ni otros sistemas de archivos.

Los JSON incluidos son los resultados base de la investigación.