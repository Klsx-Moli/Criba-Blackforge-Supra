# PULL_REQUESTS — Criba-Blackforge-Supra (2026-12-10)

Total histórico: **30 PRs**. 17 fusionados, 12 cerrados sin fusionar, **1 abierto**.

Ningún PR se ha creado, fusionado, cerrado ni comentado en esta auditoría salvo
el PR de documentación y el arreglo descritos al final.

## Abierto

| # | Título | Rama | Base | Estado | Tamaño |
|---|---|---|---|---|---|
| 49 | docs(continuity): paquete CBS de continuidad y límites de evidencia | hermes/cbs-continuity-memory-20261005 | main | abierto, no borrador, `MERGEABLE` | 12 ficheros, +3689/-0 |

**#49 no requiere acción técnica.** Es el PR #12 reabierto con base correcta
(la base original era `codex/interpreter-hardening-20261004`, por lo que al
fusionarlo no llegó nada a main). Solo documentación y `.gitattributes`. La
rama tiene 6 commits adelante y 4 únicos; los otros 2 son equivalentes.

Observación para el revisor humano: el PR toca `.gitattributes` para preservar
los bytes de cuatro ficheros citados. Es una decisión de trazabilidad, no de
código, y la justificación está en el cuerpo del PR.

## Cerrados sin fusionar (12)

| # | Rama | Base | Motivo registrado |
|---|---|---|---|
| 23 | integrate/shadow-supra-final | main | 130 adelante / 53 atrás; cerrado en favor de PR #16 |
| 21 | cb01-bank-provenance | main | Sustituido por la integración de PR #20 |
| 15 | chatgpt/reconcile-hermes-deep-20261009 | chatgpt/shadow-exe-journey-20261008 | Borrador sobre una base intermedia nunca fusionada |
| 14 | chatgpt/shadow-exe-journey-20261008 | chatgpt/shadow-supra-reliability-20261008 | Ídem |
| 13 | chatgpt/shadow-supra-reliability-20261008 | codex/interpreter-hardening-20261004 | Ídem |
| 11 | astra/blackforge-dossier-20261005 | main | BLACKFORGE en HARD_PAUSE |
| 10 | codex/interpreter-hardening-20261004 | hermes/astra/shadow-supra-20261002 | Base intermedia |
| 9 | astra/blackforge-persistence/15bc23-... | main | BLACKFORGE en HARD_PAUSE |
| 8 | astra/blackforge-safety/dfca79-... | main | BLACKFORGE en HARD_PAUSE |
| 6 | astra/supra-state/ad1a4-atomic-list-snapshot | main | Sustituido por #7 (misma función, otra rama) |
| — | (resto de la serie astra/supra-state) | main | Fusionados por otra vía |

Patrón: **siete PRs en borrador apuntaban a bases intermedias encadenadas**.
Cuando una base no se fusionó, toda la cadena quedó huérfana. Ese es el coste de
apilar borradores sin fusionar el primero: el trabajo se conserva en Git pero
deja de ser revisable como PR.

## Fusionados (17)

Números 1–5, 7, 12, 16–20, 22, 24–28, 47, 48 según el listado de la API.
Los últimos cuatro (`#24`, `#27`, `#47`, `#48`) son los que produjeron el
`main` actual (`1304649`).

## Estado de CI en main

Última ejecución sobre `main`: run `44960576857`, **2026-11-21, success**
(`Monorepo CI`), junto con `Anti-Goodhart RETRYBOX Gate` (run `44960576897`,
success).

Las ejecuciones en rojo más recientes **no son de main**: son de
`cbs/candidata-windows-86685ea` (run `48430516556`, 2026-12-09) y de
`dot/cbs-windows-candidate` (runs `48193825422`, `48193348004`). Es decir: main
está verde, la línea candidata de diciembre no.

## Pull request de esta auditoría

Ver la rama `agent/Klsx-Moli/Criba-Blackforge-Supra/20261210/fase0-baseline`:
un arreglo de código con su prueba y este paquete de documentación.
