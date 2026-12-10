# RISK_REGISTER — Criba-Blackforge-Supra (2026-12-10)

Escala: **GREEN** (asumible, reversible), **YELLOW** (requiere seguimiento),
**ORANGE** (requiere decisión antes de continuar), **RED** (parar).

Cada riesgo cita la traza que lo sostiene. Sin traza no hay riesgo declarado.

---

## ORANGE

### RC-01 · 900+ commits de trabajo autónomo fuera de `main`

- **Evidencia:** `git rev-list --count origin/main..origin/dot/cbs-windows-candidate` = 915; `…integration/cbs-autonomous` = 931. `git merge-base --is-ancestor origin/main origin/dot/cbs-windows-candidate` confirma que main es ancestro.
- **Qué significa:** existe una línea de trabajo posterior a main, de 900+ commits, que no se ha revisado. No es deuda antigua: los últimos commits son del 2026-12-08 y 2026-12-09.
- **Por qué ORANGE:** el contenido es sustancial y reciente, y su CI está en rojo (RC-03). Integrarlo sin revisión ni gates verdes es inviable; ignorarlo deja el producto real fuera de main.
- **Reversible:** sí. Nada se ha fusionado.
- **Mitigación:** declarar una de las dos líneas como candidata, exigir sus gates en verde, y revisar por bloques temáticos en PRs separados en lugar de un merge de 900 commits.
- **Decisión requerida:** del propietario. Una auditoría no elige la línea ganadora.

### RC-02 · CI en rojo en la línea candidata más reciente

- **Evidencia:** run `48430516556` (2026-12-09, `cbs/candidata-windows-86685ea`), 5 trabajos en rojo:
  - `SUPRA` → `2 failed, 699 passed` en `tests/astra_canon/test_web_ui_escape_contract.py`.
  - `CRIBA / BLACKFORGE (unit)` → fallo en el paso de pruebas.
  - `CRIBA / BLACKFORGE (remaining)` → `1747 passed, 9 skipped, 3 xfailed` y después **mypy debt gate: current=2, baseline=0** (`src/criba/interpreter_sources.py:137 [type-arg]`, `src/criba/ollama_gguf_import.py:154 [type-arg]`).
  - `CRIBA / BLACKFORGE (Linux, informativo)` → `Fatal Python error: Segmentation fault`.
  - `monorepo-result` → rojo por dependencia.
- **Por qué ORANGE:** son cuatro bloqueantes distintos, uno de ellos un segfault. Arreglarlos exige entrar en trabajo que otro agente tiene en vuelo (commits con autor `CBS Reconciliation`, `dot`, `Klsx-Moli via Codex`).
- **Reversible:** n/a (no se ha tocado).
- **Mitigación:** quien posea esa línea corrige; el arreglo es acotado (2 anotaciones de tipo y 2 pruebas de contrato de UI). Documentado, no ejecutado, por la regla de no reutilizar ramas de otro agente.

### RC-03 · `main` sin protección de rama

- **Evidencia:** la API de protección devuelve 404 para `main` (no configurada). Reproducible con `gh api repos/<owner>/<repo>/branches/main/protection`.
- **Qué significa:** cualquier `push --force` o borrado de `main` es posible; no hay revisión obligatoria ni estado de checks exigido.
- **Por qué ORANGE:** en un repositorio con 900+ commits de agentes autónomos empujando ramas, la ausencia de protección convierte un error de automatización en pérdida de historia.
- **Reversible:** sí, y de bajo coste.
- **Mitigación:** activar protección con "require pull request" y "require status checks" sobre `main`. **No ejecutado**: cambia la configuración del repositorio y requiere autorización explícita.

---

## YELLOW

### RC-04 · Doce PRs cerrados sin fusionar dejan cadenas huérfanas

- **Evidencia:** PRs #6, #8, #9, #10, #11, #13, #14, #15, #21, #23 cerrados sin merge; siete de ellos apuntaban a bases intermedias encadenadas (#13→#10→#14→#15).
- **Qué significa:** el trabajo sigue en Git, pero deja de ser revisable como PR y su relación con main se pierde.
- **Mitigación:** al cerrar un PR en borrador cuya base no se ha fusionado, registrar en el PR qué rama lo sustituye.

### RC-05 · La política de anclaje de acciones no se aplica en todos los workflows

- **Evidencia (antes del arreglo de este PR):** `ci.yml` y `shadow-windows-build-smoke.yml` anclan por SHA, mientras `anti-goodhart.yml` usaba `actions/checkout@v4` y `actions/setup-python@v5` (etiquetas flotantes). Corregido en este PR.
- **Pendiente:** `ci.yml` usa **dos SHA distintos** para `astral-sh/setup-uv` (`20cfd1bf…` en dos trabajos, `bec219d2…` en el trabajo `supra`), ambos declarando `version: 0.11.28`. No se ha tocado: sin acceso a la resolución de tags no se puede afirmar cuál corresponde a qué versión.

### RC-06 · El gate Anti-Goodhart no usa el lock

- **Evidencia:** `anti-goodhart.yml` instala con `pip install -e ".[dev,gui]"`; el resto del CI usa `uv sync --all-extras --locked`.
- **Qué significa:** ese gate puede pasar con dependencias distintas de las que se prueban en el gate principal. Si una regresión depende de una versión, el gate no la ve.
- **Mitigación:** migrarlo a `uv sync --locked`. No ejecutado: cambia el tiempo de ejecución del gate y puede destapar fallos latentes.

### RC-07 · Alertas de dependencias desactivadas

- **Evidencia:** `gh api repos/<owner>/<repo>/vulnerability-alerts` responde con las alertas desactivadas.
- **Mitigación:** activarlas. Requiere autorización (cambia configuración del repositorio).

---

## GREEN

### RC-08 · `return` dentro de `finally` en `Worker.run` (corregido)

- **Evidencia:** `python -W error::SyntaxWarning -c "compile(open('src/criba/ui/actions.py').read(),'x','exec')"` producía `SyntaxWarning: 'return' in a 'finally' block` en la línea del `except RuntimeError` del bloque `finally`.
- **Impacto real:** un `return` en `finally` descarta la excepción en vuelo. Si la ventana ya no existía y `finished.emit` lanzaba `RuntimeError`, un `SystemExit` (Ctrl-C) o cualquier fallo no-`Exception` de `fn` desaparecía sin rastro.
- **Arreglo:** `return` → `pass`, con el motivo escrito en el código.
- **Prueba:** `tests/unit/test_worker_finally_contract.py` (4 casos). Dos de ellos fallan sobre el código anterior y pasan sobre el nuevo; verificado revirtiendo el parche.
- **Riesgo:** GREEN. Cambio de una palabra, sin efecto sobre el camino feliz.

### RC-09 · Cifras de pruebas no equivalentes entre invocaciones

- **Evidencia:** `pytest -q` recoge 2785 casos; `pytest tests/ -q` recoge 2719. La diferencia son pruebas fuera de `tests/` que la primera invocación sí incluye.
- **Impacto:** comparar un "antes" con una invocación y un "después" con otra produce una falsa regresión de 66 casos.
- **Mitigación:** fijar el comando canónico en la documentación del repo.
