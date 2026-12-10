# PENDING — Criba-Blackforge-Supra (2026-12-10)

Cada pendiente con su bloqueo y con lo que haría falta para cerrarlo. Nada de
esta lista se ha simulado.

## Bloqueado por decisión del propietario

| # | Pendiente | Bloqueo | Coste estimado |
|---|---|---|---|
| P-01 | Elegir la línea candidata (`dot/cbs-windows-candidate` 915 adelante vs `integration/cbs-autonomous` 931 adelante) | Decisión de producto: son dos historias divergentes | 1 decisión |
| P-02 | Integrar la línea elegida por bloques temáticos | Depende de P-01 | 5–10 PRs |
| P-03 | Cerrar o reclasificar los 19 issues AUDIT33 | 8 llevan `needs-owner-decision` | 1 sesión de triaje |
| P-04 | Activar protección de rama en `main` (PR obligatorio + checks) | Cambia configuración del repositorio | 5 minutos |
| P-05 | Activar alertas de dependencias | Ídem | 2 minutos |
| P-06 | Borrar las 17 ramas contenidas en main | Borrado de ramas: requiere autorización explícita | 10 minutos |
| P-07 | Fusionar o descartar PR #49 | Revisión humana de documentación | 20 minutos |

## Bloqueado por trabajo ajeno en vuelo

| # | Pendiente | Bloqueo |
|---|---|---|
| P-08 | Arreglar `tests/astra_canon/test_web_ui_escape_contract.py` (2 fallos) | Vive en la rama de otro agente; no se reutilizan ramas ajenas |
| P-09 | Arreglar la deuda mypy de la línea candidata (`interpreter_sources.py:137`, `ollama_gguf_import.py:154`, `[type-arg]`) | Ídem. Arreglo trivial una vez se posea la rama |
| P-10 | Diagnosticar el `Fatal Python error: Segmentation fault` del trabajo Linux informativo | Se reproduce en CI de esa rama; sin el entorno de esa rama no es reproducible en local |
| P-11 | Averiguar por qué el trabajo `CRIBA / BLACKFORGE (unit)` de la línea candidata falla | Su log está truncado en el paso de pruebas; requiere reproducción sobre esa rama |

## Incógnitas abiertas (sin bloqueo, sin respuesta)

| # | Incógnita | Qué la resolvería |
|---|---|---|
| Q-01 | Por qué 11 pruebas pasan de "pasan" a "omitidas" entre dos invocaciones idénticas en el mismo contenedor | `pytest -q -rs` sobre ambas y diff de motivos de omisión |
| Q-02 | Qué versión corresponde a cada uno de los dos SHA distintos de `astral-sh/setup-uv` en `ci.yml` (`20cfd1bf…` y `bec219d2…`), ambos declarando `0.11.28` | Consultar la resolución de tags del repositorio de la acción |
| Q-03 | Si `campaign/cbs-final-32-40` (302 commits) aporta algo que no esté ya en `dot/cbs-windows-candidate` | Diff de árboles entre ambas puntas |

## Verificado y descartado

| Elemento | Conclusión |
|---|---|
| CI de `main` | Verde (run `44960576857`, 2026-11-21). No hay nada que reparar |
| Deuda mypy en main | 0 errores en 183 ficheros |
| Lint en main (selección de CI) | Limpio |
| `hermes/astra/p0-state-utf8-persistence` y `p1-golden-blob-path` | 0 commits únicos: su contenido ya está en main |
| Las tres `cbs/candidata-windows-*` | Ancestros de `dot/cbs-windows-candidate`: no requieren integración propia |
