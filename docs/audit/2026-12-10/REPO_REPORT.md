# REPO_REPORT — Criba-Blackforge-Supra (2026-12-10)

**Repositorio:** monorepo de dos componentes, `criba-blackforge` (producto) y `supra` (motor).
**Rama base:** `main` en `1304649` ("Merge pull request #48"). 751 commits.
**Entorno de medición:** Linux x86_64, Python 3.14.8, `uv` con `--locked`, Qt offscreen.
**Método:** worktree en `.agents/worktrees/Criba-Blackforge-Supra/fase0`, creado desde `origin/main`.

---

## 1. Línea base medida

| Comprobación | Comando | Resultado |
|---|---|---|
| Pruebas CRIBA/BLACKFORGE | `uv run --locked pytest -q` (en `criba-blackforge/`) | **2750 pasan, 31 omitidas, 3 xfail** en 283 s |
| Pruebas SUPRA | `uv run --locked pytest -q --no-header` (en `supra/`) | **429 pasan** en 5 s |
| mypy | `uv run --locked python scripts/check_mypy_baseline.py` | **0 errores**, 183 ficheros, deuda 0/0 |
| Ruff (selección de CI) | `ruff check … --select E9,F63,F7,F82,F601,F811,B023` | limpio |
| CI en main | `gh run list -b main` | **verde**: run `44960576857` (Monorepo CI) y `44960576897` (Anti-Goodhart), 2026-11-21 |

Conclusión de la línea base: **`main` está sano**. No hay pruebas rojas, ni deuda de tipos, ni lint pendiente. El repositorio no necesita rescate; necesita reconciliación y protección.

Advertencia de método: `pytest -q` y `pytest tests/ -q` **no recogen lo mismo** (2785 frente a 2719 casos: hay pruebas fuera de `tests/`). Comparar una invocación con otra produce una falsa regresión.

## 2. Arreglo aplicado

### 2.1 `return` dentro de `finally` en `Worker.run`

`criba-blackforge/src/criba/ui/actions.py` contenía:

```python
finally:
    try:
        self.signals.finished.emit()
    except RuntimeError:
        return   # <-- descarta la excepcion en vuelo
```

Python lo señala con `SyntaxWarning: 'return' in a 'finally' block`. El efecto no
es cosmético: un `return` en `finally` **sustituye** la excepción que estuviera
propagándose. En este punto concreto, si la ventana ya estaba destruida,
`finished.emit` lanza `RuntimeError`, y ese `return` descartaba cualquier
excepción previa: un `SystemExit` (Ctrl-C durante una operación larga) o
cualquier fallo no derivado de `Exception` dentro de `fn`.

Cambio: `return` → `pass`, con el motivo escrito en el propio código.
Fichero de prueba nuevo: `tests/unit/test_worker_finally_contract.py` (4 casos).

**Prueba de reversión ejecutada:**

```
git checkout -- src/criba/ui/actions.py   ->  2 failed, 2 passed
(reaplicado el parche)                    ->  4 passed
```

Los dos casos que fallan sobre el código original son exactamente los que
describen el defecto: la pérdida de la excepción en vuelo y la advertencia de
compilación.

### 2.2 Anclaje de acciones en `anti-goodhart.yml`

`ci.yml` y `shadow-windows-build-smoke.yml` anclan cada acción de terceros por
SHA, como exige su propia política de cadena de suministro. `anti-goodhart.yml`
usaba etiquetas flotantes (`actions/checkout@v4`, `actions/setup-python@v5`).
Se alinean con los mismos SHA que ya usa el repositorio. Sin cambio de
comportamiento; se elimina la deriva de una etiqueta.

## 3. Después del cambio

| Comprobación | Antes | Después |
|---|---|---|
| Fallos de prueba (CRIBA) | 0 | **0** |
| Pasan (CRIBA) | 2750 | 2743 |
| Omitidas (CRIBA) | 31 | 42 |
| Casos recogidos | 2784 | 2788 (+4 pruebas nuevas) |
| mypy | 0 errores | 0 errores |
| Ruff (selección CI) | limpio | limpio |

El recuento de aprobadas baja en 7 y el de omitidas sube en 11. Las 4 pruebas
nuevas explican +4; el resto es un desplazamiento de 11 casos que pasaron a
omitirse. **Causa no identificada** y registrada como incógnita en `PENDING.md`:
las pruebas del repo tienen guardas condicionales por recursos (puertos, binario
`node`, disponibilidad de GPU) y el recuento de omitidas ya variaba entre
invocaciones antes de este cambio. Ninguna prueba pasó a fallar.

## 4. Lo que no se ha tocado, y por qué

| Elemento | Motivo |
|---|---|
| Las 6 ramas de diciembre (900+ commits) | Trabajo en vuelo de otro agente (`CBS Reconciliation`, `dot`, `Codex`). La regla de aislamiento prohíbe reutilizar sus ramas |
| Los 4 bloqueantes de CI de `cbs/candidata-windows-86685ea` | Viven en esa rama, no en main. Documentados en `RISK_REGISTER.md` (RC-02) |
| Los 19 issues AUDIT33 | 8 llevan `needs-owner-decision`. Cerrarlos sin decisión del propietario sería inventar criterio de producto |
| El PR #49 | Es de revisión humana; está `MERGEABLE` y solo toca documentación |
| Protección de rama y alertas de dependencias | Cambian configuración del repositorio; requieren autorización |
| Las 17 ramas contenidas en main | El borrado de ramas exige autorización explícita |

## 5. Documentos de esta auditoría

- `BRANCH_MAP.md` — 57 ramas clasificadas con números y una corrección de método.
- `RISK_REGISTER.md` — 9 riesgos, 3 en ORANGE.
- `PULL_REQUESTS.md` — 30 PRs, 1 abierto.
- `PENDING.md` — lo que queda y qué lo bloquea.

## 6. Resumen ejecutivo

`main` está verde (2750 + 429 pruebas, mypy 0, ruff limpio) y no necesita
rescate. El riesgo real está fuera de main: dos líneas de trabajo de diciembre
con 915 y 931 commits por delante, CI en rojo en la más reciente, y `main` sin
protección de rama. Se corrige un defecto real de manejo de excepciones en el
worker de UI (con prueba que se demuestra fallando) y se ancla una acción que
usaba etiqueta flotante.

**Tres riesgos principales:** (1) 900+ commits sin revisar fuera de main;
(2) CI rojo con un segfault en la línea candidata; (3) `main` sin protección.

**Siguiente acción:** que el propietario declare cuál de las dos líneas
(`dot/cbs-windows-candidate` o `integration/cbs-autonomous`) es la candidata, y
que su CI llegue a verde antes de abrir un PR de integración por bloques.

## Verificación en CI de esta rama

| Workflow | Run | Resultado |
|---|---|---|
| Monorepo CI (+ Anti-Goodhart 48436348017 y Shadow smoke 48436348021) | `48436347972` | **success** |

Medido el 2026-12-10 sobre `agent/Klsx-Moli/Criba-Blackforge-Supra/20261210/fase0-baseline`. No es una promesa: es el resultado del pipeline del repositorio sobre estos commits.
