# BRANCH_MAP — Criba-Blackforge-Supra (2026-12-10)

Medido con `git fetch --all --prune` sobre `origin`, con `main` en `1304649`.
Para cada rama: commits que main no tiene (**adelante**), commits que la rama no
tiene de main (**atrás**), y commits cuyo contenido no está ya en main según
`git cherry` (**únicos**).

Comando base: `git rev-list --left-right --count origin/main...origin/<rama>` +
`git cherry origin/main origin/<rama>`.

> **Nota de método.** `--left-right` devuelve primero lo que solo está en el
> lado izquierdo. Leerlo al revés convierte las seis ramas de diciembre en
> "ancestros obsoletos". Verificado con `git merge-base --is-ancestor`.

## Resumen: 57 ramas (56 + main)

| Cubo | Ramas | Lectura |
|---|---|---|
| Contenidas en main (0 adelante) | 17 | Nada que integrar. Borrado solo con autorización explícita |
| Equivalentes (0 únicos, >0 adelante) | 2 | El contenido ya está en main con otra identidad de commit |
| Lineales por delante (0 atrás, >0 adelante) | 11 | `main` es ancestro: el trabajo es íntegramente posterior |
| Divergentes (>0 atrás y >0 adelante) | 27 | Requieren revisión manual, no merge automático |

## Hallazgo principal: hay una sola punta de la línea de diciembre

Las tres ramas `cbs/candidata-windows-*` y `campaign/cbs-final-32-40` **son
ancestros** de `dot/cbs-windows-candidate`, comprobado con
`git merge-base --is-ancestor`:

```
cbs/candidata-windows-c82a892    -> ancestro de dot/cbs-windows-candidate
cbs/candidata-windows-d0778d8    -> ancestro de dot/cbs-windows-candidate
cbs/candidata-windows-86685ea    -> ancestro de dot/cbs-windows-candidate
campaign/cbs-final-32-40         -> ancestro de dot/cbs-windows-candidate
campaign/cbs-final-32-40         -> ancestro de integration/cbs-autonomous
```

Consecuencia: cuatro de esas ramas no necesitan integración propia. Solo hay
**dos líneas vivas y divergentes entre sí**:

- `dot/cbs-windows-candidate` — 915 adelante, 0 atrás, 1666 commits, último 2026-12-09.
- `integration/cbs-autonomous` — 931 adelante, 0 atrás, último 2026-12-06.

Ambas tienen a `main` como ancestro, así que un merge sería fast-forward en
historia pero no en contenido: son 900+ commits de trabajo autónomo sin revisar.

## Líneas por delante de main (candidatas a integración, no a merge directo)

| Rama | Adelante | Únicos | Último | Autor del último commit |
|---|---|---|---|---|
| integration/cbs-autonomous | 931 | 931 | 2026-12-06 | Klsx-Moli via Codex |
| dot/cbs-windows-candidate | 915 | 915 | 2026-12-09 | Klsx-Moli |
| cbs/candidata-windows-86685ea | 912 | 912 | 2026-12-08 | CBS Reconciliation |
| cbs/candidata-windows-d0778d8 | 911 | 911 | 2026-12-08 | CBS Reconciliation |
| cbs/candidata-windows-c82a892 | 910 | 910 | 2026-12-08 | dot |
| campaign/cbs-final-32-40 | 302 | 302 | 2026-11-23 | Klsx-Moli |
| hermes/cbs-continuity-memory-20261005 | 6 | 4 | 2026-11-22 | Hermes |
| handoff/cbs-final-20261122 | 4 | 4 | 2026-11-23 | Hermes |
| fix/storage-decision-evidence-race-20261122 | 1 | 1 | 2026-11-22 | Klsx-Moli |
| fix/shadow-3-wiring-20261122 | 1 | 1 | 2026-11-22 | Hermes |
| research/cbs-semantic-g0-draft-20261122 | 1 | 1 | 2026-11-22 | Klsx-Moli |

`hermes/cbs-continuity-memory-20261005` es la rama del PR #49 abierto.

## Contenidas en main — sin trabajo pendiente (17)

```
audit/fase0-fase1                                 (0 adelante, 54 atrás)
campana/ex-00-revalidar-alcance                   (0, 46)
campana/ex-01-descomponer-brechas                 (0, 45)
cb01-bank-provenance-work                         (0, 64)
chatgpt/audit33-ci-contracts-20261108             (0, 17)
chatgpt/criba-shadow-supra-main-candidate-20261009 (0, 93)
chatgpt/reconcile-hermes-deep-20261009            (0, 109)
chatgpt/shadow-exe-journey-20261008               (0, 113)
chatgpt/shadow-supra-reliability-20261008         (0, 133)
fix/acceptance-critique-lotes3-4-20261101         (0, 37)
fix/acceptance-http-budget-20261121               (0, 1)
fix/ci-green-20261106                             (0, 25)
fix/pr27-ci-20261121                              (0, 3)
fix/provider-contracts-20261101                   (0, 47)
hermes/astra/shadow-supra-20261002                (0, 156)
hermes/reconcile-deep-execution-20261009          (0, 94)
reconcile/local-vs-remote                         (0, 166)
```

Ninguna se borra en esta auditoría: el borrado de ramas exige autorización
explícita del propietario.

## Equivalentes — contenido ya en main con otra identidad (2)

| Rama | Adelante | Únicos | Equivalentes |
|---|---|---|---|
| hermes/astra/p1-golden-blob-path | 2 | 0 | 2 |
| hermes/astra/p0-state-utf8-persistence | 1 | 0 | 1 |

`docs/audit/BRANCH_CLASSIFICATION_FINAL_20261017.md` las marcaba como riesgo de
regresión ("elimina `_persisted_error_kind` + `ProjectStateLoadError`"). Los
datos de hoy dicen que su contenido ya está en main: no hay nada que fusionar,
y fusionarlas sí reintroduciría el riesgo que aquel documento advertía.

## Divergentes con contenido único antiguo (27)

Trabajo de septiembre-octubre sobre una base que main reescribió después. La
columna "atrás" es de 28 a 178 commits: portarlas no es un merge, es un
transplante manual con conflicto garantizado.

| Rama | Adelante | Atrás | Únicos |
|---|---|---|---|
| integrate/shadow-supra-final | 130 | 53 | 122 |
| chatgpt/forensic-all-fixes-20261001 | 27 | 168 | 27 |
| hermes/local-snapshot-20261009-pr9-persistence | 18 | 168 | 18 |
| astra/blackforge-persistence/15bc23-durable-agentic-audit | 17 | 168 | 17 |
| hermes/cloud-provider-layer-20261013 | 17 | 53 | 17 |
| astra5-20260930-criba-type-debt | 9 | 174 | 9 |
| hermes/deep-execution-20261005 | 9 | 149 | 4 (5 equivalentes) |
| int/reconcile-20261103 | 8 | 28 | 8 |
| hermes/banco-grammar-04 | 7 | 94 | 7 |
| astra/blackforge-safety/dfca79-auth-state-failclosed | 6 | 169 | 6 |
| astra/supra-state/ad1a4-atomic-list-snapshot | 6 | 170 | 6 |
| astra/supra-state/edd50814-corrupt-state-load | 6 | 171 | 6 |
| codex/interpreter-hardening-20261004 | 6 | 2 | 4 |
| hermes/local-snapshot-20261009-convergence-audit | 4 | 168 | 4 |
| astra/criba-outcome/edd50814-aware-timestamps | 3 | 171 | 3 |
| astra/supra-state/dfca79-atomic-list-snapshot | 3 | 169 | 3 |
| hermes/banco-trace-04a-20261010 | 3 | 94 | 3 |
| hermes/cbs-pr8-11-convergence-audit | 3 | 168 | 3 |
| hermes/local-snapshot-20261009-dossier | 3 | 168 | 3 |
| astra/blackforge-dossier-20261005 | 2 | 168 | 2 |
| astra/criba-core/22813e65-lottery-storage-integrity | 2 | 173 | 2 |
| astra/supra-state/22813e65-persistence-rollback | 2 | 173 | 2 |
| cb01-bank-provenance | 1 | 89 | 1 |
| hermes/audit-snapshot-20261009 | 1 | 168 | 1 |
| hermes/local-snapshot-20261009-eval-cbs | 1 | 168 | 1 |
| hermes/local-snapshot-20261009-main-baseline | 1 | 168 | 1 |
| wip/main-dossier-20261103 | 1 | 47 | 1 |

## Relación con la clasificación previa (2026-10-17)

`docs/audit/BRANCH_CLASSIFICATION_FINAL_20261017.md` clasificó 37 refs: 6
integradas, 3 absorbidas, 5 snapshots preservados, 22 diferidas. Este documento
no la contradice: la extiende a 57 refs y añade las 20 ramas creadas después
(`cbs/*`, `campaign/*`, `dot/*`, `integration/*`, `handoff/*`, `fix/*`,
`research/*`). Las únicas correcciones son las dos ramas "equivalentes" del
apartado anterior y el sentido de la relación con main en las seis ramas de
diciembre.
