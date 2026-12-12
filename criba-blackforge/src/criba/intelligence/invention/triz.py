"""Data-oriented TRIZ principle registry (P09-T05 / T057).

Verifiable, immutable catalog of the 40 canonical TRIZ principles in stable
order, each result explicitly traceable to blueprint technique T057.

Honest scope (no unsupported claims):
- The 40 principle names are the widely published canonical list; the short
  descriptions are paraphrases written for this registry.
- NO 39x39 contradiction matrix is implemented, embedded or simulated here.
  A matrix requires a documented, licensed numeric dataset; without such a
  source this module exposes `CONTRADICTION_MATRIX_AVAILABLE = False` instead
  of fabricating one.
- A principle in this registry is a reasoning prompt only: listing it does NOT
  assert that any derived proposal is feasible, novel or patentable.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypedDict

from ..contracts import InventionCandidate

TRIZ_TECHNIQUE_ID = "T057"

#: Explicitly False until a sourced, licensed contradiction-matrix dataset is
#: provided. Consumers must check this instead of assuming matrix support.
CONTRADICTION_MATRIX_AVAILABLE = False

PRINCIPLES_COUNT = 40


@dataclass(frozen=True)
class TrizPrinciple:
    """Immutable TRIZ principle entry, traceable to its blueprint technique."""

    number: int
    name: str
    description: str
    technique_id: str = TRIZ_TECHNIQUE_ID

    def __post_init__(self) -> None:
        if not 1 <= self.number <= PRINCIPLES_COUNT:
            raise ValueError(f"principle number out of range 1..{PRINCIPLES_COUNT}: {self.number}")
        if not self.name.strip():
            raise ValueError("principle name must not be empty")
        if not self.description.strip():
            raise ValueError("principle description must not be empty")
        if self.technique_id != TRIZ_TECHNIQUE_ID:
            raise ValueError(f"technique_id must be {TRIZ_TECHNIQUE_ID}")


    def to_dict(self) -> dict[str, int | str]:
        return {
            "number": self.number,
            "name": self.name,
            "description": self.description,
            "technique_id": self.technique_id,
        }


_PRINCIPLES: tuple[TrizPrinciple, ...] = (
    TrizPrinciple(1, "Segmentation", "Divide an object or process into independent parts."),
    TrizPrinciple(2, "Taking out", "Separate the only necessary part or property from the whole."),
    TrizPrinciple(3, "Local quality", "Make each part perform best under its own local conditions."),
    TrizPrinciple(4, "Asymmetry", "Replace symmetrical shapes or actions with asymmetrical ones."),
    TrizPrinciple(5, "Merging", "Bring similar or contiguous objects together into one structure."),
    TrizPrinciple(6, "Universality", "Make one object perform several functions."),
    TrizPrinciple(7, "Nesting", "Place one object inside another, like a matryoshka doll."),
    TrizPrinciple(8, "Anti-weight", "Counteract an object's weight by merging it with lift or support."),
    TrizPrinciple(9, "Preliminary anti-action", "Introduce the opposite action beforehand to control a harmful one."),
    TrizPrinciple(10, "Preliminary action", "Prepare required changes in advance, fully or partially."),
    TrizPrinciple(11, "Beforehand cushion", "Prepare emergency means before an action becomes critical."),
    TrizPrinciple(12, "Equipotentiality", "Avoid raising or lowering objects by working in a constant-potential field."),
    TrizPrinciple(13, "Inversion", "Do the opposite: invert the action, make movable parts fixed."),
    TrizPrinciple(14, "Spheroidality", "Replace straight lines and flat surfaces with curves and spheres."),
    TrizPrinciple(15, "Dynamics", "Allow characteristics of an object to change for optimal performance."),
    TrizPrinciple(16, "Partial or excessive actions", "Slightly under- or over-do when exact results are hard."),
    TrizPrinciple(17, "Another dimension", "Move an object to a different dimension or layering."),
    TrizPrinciple(18, "Mechanical vibration", "Cause an object to oscillate or vary its frequency."),
    TrizPrinciple(19, "Periodic action", "Replace continuous action with periodic or impulse action."),
    TrizPrinciple(20, "Continuity of useful action", "Keep the useful action running without pauses."),
    TrizPrinciple(21, "Rushing", "Perform harmful or hazardous steps quickly."),
    TrizPrinciple(22, "Convert harm into benefit", "Use a harmful effect to achieve a useful one."),
    TrizPrinciple(23, "Feedback", "Introduce or invert feedback to control a process."),
    TrizPrinciple(24, "Intermediary", "Use an intermediate carrier or process between two objects."),
    TrizPrinciple(25, "Self-service", "Make an object serve itself by performing auxiliary functions."),
    TrizPrinciple(26, "Copying", "Replace an object with simple, available or optical copies."),
    TrizPrinciple(27, "Cheap short-living objects", "Replace an expensive object with many cheap disposable ones."),
    TrizPrinciple(28, "Mechanics substitution", "Replace mechanical means with sensory, electromagnetic or field means."),
    TrizPrinciple(29, "Pneumatics and hydraulics", "Use gas or liquid instead of solid parts."),
    TrizPrinciple(30, "Flexible shells and thin films", "Replace rigid structures with flexible shells or films."),
    TrizPrinciple(31, "Porous materials", "Make an object porous or add porous elements."),
    TrizPrinciple(32, "Color changes", "Change an object's color, transparency or emissivity."),
    TrizPrinciple(33, "Homogeneity", "Make interacting objects from the same material."),
    TrizPrinciple(34, "Discarding and recovering", "Discard used-up parts and restore them during work."),
    TrizPrinciple(35, "Parameter changes", "Change an object's physical state, density, flexibility or temperature."),
    TrizPrinciple(36, "Phase transitions", "Exploit the phenomena that occur during phase changes."),
    TrizPrinciple(37, "Thermal expansion", "Use expansion or contraction from heating or cooling."),
    TrizPrinciple(38, "Strong oxidants", "Replace normal air with enriched or ionized oxygen."),
    TrizPrinciple(39, "Inert atmosphere", "Replace the normal environment with an inert one."),
    TrizPrinciple(40, "Composite materials", "Change from uniform to composite materials."),
)


def list_principles() -> tuple[TrizPrinciple, ...]:
    """Return all 40 canonical principles in stable ascending-number order."""
    return _PRINCIPLES


def get_principle(number: int) -> TrizPrinciple:
    """Return the principle with the given number (1..40).

    Raises KeyError for any number outside the registry, so an invalid lookup
    fails loudly instead of silently returning a substitute.
    """
    if not 1 <= number <= PRINCIPLES_COUNT:
        raise KeyError(f"unknown TRIZ principle number: {number}")
    return _PRINCIPLES[number - 1]


def generate_triz_hypotheses(
    problem: str, *, limit: int = 40
) -> list[InventionCandidate]:
    """Produce deterministic TRIZ reasoning prompts, never asserted solutions.

    Each of the canonical principles becomes one InventionCandidate prompt
    bound to T057. A prompt is a question for investigation; it does NOT
    assert feasibility, novelty or patentability, and no contradiction matrix
    is consulted (see CONTRADICTION_MATRIX_AVAILABLE).
    """
    normalized_problem = problem.strip()
    if not normalized_problem:
        raise ValueError("problem must not be empty")
    if limit < 0:
        raise ValueError("limit must not be negative")
    candidates: list[InventionCandidate] = []
    for principle in _PRINCIPLES[:limit]:
        candidates.append(
            InventionCandidate(
                title=f"TRIZ {principle.number:02d}: {principle.name}",
                description=(
                    f"{TRIZ_TECHNIQUE_ID} TRIZ hypothesis prompt for '{normalized_problem}': "
                    f"{principle.description} This is a reasoning prompt from the canonical "
                    "principle list, not evidence of feasibility, novelty or patentability."
                ),
                operators=("T057",),
            )
        )
    return candidates


class TrizPreparedPrompt(TypedDict):
    number: int
    name: str
    technique_id: str
    problem: str
    prompt: str
    kind: str
    validation: str
    matrix_available: bool


def prepare_triz_selection(problem: str, principle_numbers: object) -> list[TrizPreparedPrompt]:
    """Prepare reasoning questions in the caller's explicit order, without execution."""
    normalized = problem.strip()
    if not normalized:
        raise ValueError("T057 requiere un problema no vacío")
    if (
        not isinstance(principle_numbers, list)
        or not 1 <= len(principle_numbers) <= PRINCIPLES_COUNT
        or any(type(number) is not int or not 1 <= number <= PRINCIPLES_COUNT
               for number in principle_numbers)
        or len(set(principle_numbers)) != len(principle_numbers)
    ):
        raise ValueError("principle_numbers debe contener enteros distintos entre 1 y 40")
    selected = [get_principle(number) for number in principle_numbers]
    return [
        {
            "number": principle.number,
            "name": principle.name,
            "technique_id": principle.technique_id,
            "problem": normalized,
            "prompt": (
                f"Problema: {normalized}. {principle.description} "
                "¿Qué cambio concreto aplicaría el principio? "
                "Define una comparación medible y una condición de fracaso."
            ),
            "kind": "HYPOTHESIS_PROMPT",
            "validation": "NOT_VERIFIED",
            "matrix_available": CONTRADICTION_MATRIX_AVAILABLE,
        }
        for principle in selected
    ]


class TrizTradeoffPrompt(TypedDict):
    number: int
    prompt: str


class TrizDeclaredTradeoff(TypedDict):
    problem: str
    improve: str
    protect: str
    input_status: str
    selection_source: str
    validation: str
    matrix_available: bool
    prompts: list[TrizTradeoffPrompt]


def _tradeoff_text(value: object, field: str, limit: int) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= limit:
        raise ValueError(f"{field} debe contener entre 1 y {limit} caracteres")
    normalized = " ".join(value.split())
    if not normalized or not normalized.isprintable():
        raise ValueError(f"{field} debe contener texto visible")
    return normalized


def prepare_declared_tradeoff(
    *, problem: object, improve: object, protect: object, principle_numbers: object
) -> TrizDeclaredTradeoff:
    """Prepare questions for an explicitly declared tradeoff.

    This neither mines contradictions from text nor checks that one exists.
    Principle choice and its order remain the caller's, not a matrix result.
    """
    context = _tradeoff_text(problem, "problem", 2000)
    target = _tradeoff_text(improve, "improve", 500)
    safeguard = _tradeoff_text(protect, "protect", 500)
    if target.casefold() == safeguard.casefold():
        raise ValueError("improve y protect deben describir condiciones distintas")
    selected = prepare_triz_selection(context, principle_numbers)
    return {
        "problem": context,
        "improve": target,
        "protect": safeguard,
        "input_status": "USER_DECLARED_UNVERIFIED",
        "selection_source": "CALLER",
        "validation": "NOT_VERIFIED",
        "matrix_available": CONTRADICTION_MATRIX_AVAILABLE,
        "prompts": [
            {
                "number": row["number"],
                "prompt": (
                    f"{row['prompt']} Objetivo de mejora: {target}. "
                    f"Condición a preservar: {safeguard}. "
                    "Mide ambos por separado antes y después; "
                    "rechaza la hipótesis si no se preserva la condición."
                ),
            }
            for row in selected
        ],
    }


class CatalogTrizTrace(TypedDict):
    operator_id: str
    catalog_transformation: str
    input_status: str
    reported_operation: str | None
    validation: str
    matrix_available: bool


def catalog_triz_trace(entry: Mapping[str, object]) -> list[CatalogTrizTrace]:
    """Describe catalog records and positional claims, never causal proof.

    The two ordered records are the local input prepared for interpretation,
    not a receipt for a request or proof that a model applied them.
    The transformation is from that snapshot, not read from the current
    catalog. History or caller-supplied methods can differ from it.
    """
    raw = entry.get("cross_operational_records")
    if not isinstance(raw, list) or len(raw) != 2 or not all(isinstance(r, dict) for r in raw):
        return []
    ids = [r.get("id") for r in raw]
    matched = (
        entry.get("method_ids") == ids
        and all(isinstance(item, str) and item for item in ids)
        and ids[0] != ids[1]
    )
    contributions = entry.get("aportacion_por_tecnica")
    declared = (
        contributions
        if matched and entry.get("estado_interpretacion") == "PROPUESTA"
        and isinstance(contributions, list) and len(contributions) == 2
        and all(isinstance(item, str) and item.strip() for item in contributions)
        else None
    )
    result: list[CatalogTrizTrace] = []
    for index, record in enumerate(raw):
        operator_id = record.get("id")
        operation = record.get("operator_record")
        if (
            operator_id not in ("OP-TRIZ-01", "OP-TRIZ-02", "OP-TRIZ-03")
            or record.get("source") != "triz_koestler"
            or not isinstance(operation, dict)
            or operation.get("operator_id") != operator_id
        ):
            continue
        transformation = operation.get("transformation")
        if not isinstance(transformation, str) or not transformation.strip():
            continue
        result.append({
            "operator_id": operator_id,
            "catalog_transformation": transformation.strip()[:600],
            "input_status": "PREPARED_FOR_INTERPRETATION" if matched else "UNKNOWN",
            "reported_operation": declared[index].strip()[:300] if declared else None,
            "validation": "NOT_VERIFIED",
            "matrix_available": CONTRADICTION_MATRIX_AVAILABLE,
        })
    return result
