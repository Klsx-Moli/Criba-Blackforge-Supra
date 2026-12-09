from copy import deepcopy
import pytest

from criba.ui import actions
from shadow_window import ShadowWindow

QUERY = "Reducir los errores de registro municipal al copiar expedientes"
MECH = "Un dígito de control detecta errores en los números de expediente."
METRIC = "errores de transcripción por cien expedientes"

def entry(title, *, anchored=False, score=0.4172):
    item = {
        "title": title,
        "estado_interpretacion": "PROPUESTA",
        "hipotesis": "Comprobar el dato transcrito antes de guardar permite pedir revisión.",
        "mecanismo": MECH if anchored else "Redistribuir los turnos para acortar la cola de entrada.",
        "prueba": {"metrica": METRIC if anchored else "tiempo de espera"},
        "score": score,
        "critica": {"evaluation_status": "CRITIQUED", "respuesta": {"pertinente": True}},
    }
    if anchored:
        item["critica"]["respuesta"]["correspondencia"] = {
            "objetivo_cita": "errores de registro municipal",
            "mecanismo_cita": "dígito de control",
            "metrica_cita": METRIC,
            "vinculo": "El control detecta errores de copia antes de su registro.",
            "mejora_objetivo": True,
        }
    return item

@pytest.mark.parametrize("kind, expected", [
    ("tied", 1), ("different_score", 0), ("unknown", 0),
    ("false_metric", 0), ("critic_rejected", 0), ("reversed", 0),
])
def test_shadow_first_proposal_uses_anchored_evidence_without_reordering(qtbot,tmp_path,kind,expected):
    a=entry("Atender la cola")
    b=entry("Detectar errores al copiar",anchored=True)
    if kind=="different_score":
        b["score"]=0.39
    elif kind=="unknown":
        b["critica"]["respuesta"].pop("correspondencia")
    elif kind=="false_metric":
        b["critica"]["respuesta"]["correspondencia"]["metrica_cita"]="tiempo de espera"
    elif kind=="critic_rejected":
        b["critica"]["evaluation_status"]="REJECTED"
    rows=[b,a] if kind=="reversed" else [a,b]
    sheet={"query":QUERY,"entries":rows}
    original=deepcopy(sheet)
    win=ShadowWindow(database=str(tmp_path/"shadow.sqlite3"))
    qtbot.addWidget(win)
    actions._render_interpreter_outputs(win,sheet)
    assert sheet==original
    assert win.candidates.interpretation_entries==original["entries"]
    assert win.candidates.interpretation_index==expected
    assert rows[expected]["mecanismo"] in win.candidates.interpretation_output.toPlainText()

