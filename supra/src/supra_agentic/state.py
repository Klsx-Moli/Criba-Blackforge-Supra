"""Thread-safe file-backed project state manager.

Filesystem storage is classified honestly as local, configured, or instance
ephemeral. A configured path may be durable only when the deployment mounts
a durable external backend there.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any

from .models import (
    MAX_SAFE_ATTEMPT_GENERATION,
    CheckpointRecord,
    ProjectPosture,
    RestrictedExecutionResult,
    StrategyCandidate,
    StructuredDecomposition,
    TaskmasterStage,
    VerificationReport,
    candidate_execution_identity,
    current_authoritative_execution,
    current_verification_pass,
    delivery_hash_matches,
    is_sha256_version,
    verification_binding_matches,
)

logger = logging.getLogger("supra_agentic.state")

_PROJECT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class StaleProjectSnapshotError(ValueError):
    """A producer tried to commit against a superseded project snapshot."""


class DuplicateProjectError(ValueError):
    """Raised when project creation would overwrite existing persisted state."""


def _persisted_error_kind(error_type: str) -> str:
    """Map a safe exception class name to a stable persisted-artifact category."""
    if error_type in {"JSONDecodeError", "UnicodeDecodeError"}:
        return "CORRUPT_JSON"
    if error_type == "ValidationError":
        return "INCOMPATIBLE_SCHEMA"
    return "UNREADABLE"


class ProjectStateLoadError(RuntimeError):
    """Raised when a persisted project exists but cannot be trusted or decoded."""

    def __init__(self, project_id: str, error_type: str) -> None:
        self.project_id = project_id
        self.error_type = error_type
        super().__init__(
            f"persisted project {project_id!r} is corrupt or incompatible ({error_type})"
        )

    @property
    def kind(self) -> str:
        """Sanitized semantic class for API consumers; never expose file contents."""
        return _persisted_error_kind(self.error_type)


# Where a served posture came from. Declared, never inferred by the consumer.
PROVENANCE_ARTIFACT = "PERSISTED_STATE"
PROVENANCE_MEMORY_CACHE = "IN_PROCESS_MEMORY_CACHE"

# Verification verdict for the durable copy that backs the served posture.
# These are four distinct facts; collapsing them is what made a cached read
# indistinguishable from a persisted one.
ARTIFACT_VERIFIED = "VERIFIED_FROM_ARTIFACT"
ARTIFACT_MATCHES_CACHE = "MATCHES_CACHE"
ARTIFACT_DIVERGES = "DIVERGES_FROM_CACHE"
ARTIFACT_UNVERIFIABLE = "UNVERIFIABLE"
ARTIFACT_MISSING = "MISSING"


def _validate_project_id(project_id: str) -> str:
    """Return a storage-safe project identifier or reject it."""
    if not _PROJECT_ID_RE.fullmatch(project_id) or project_id in {".", ".."}:
        raise ValueError("project_id must be 1-64 storage-safe ASCII characters")
    return project_id


def _get_storage_configuration(
    explicit: Path | str | None = None,
) -> tuple[Path, str]:
    """Resolve filesystem location without claiming unverified durability."""
    if explicit is not None:
        return Path(explicit), "CONFIGURED_FILESYSTEM"
    for env_var in ("SUPRA_STORAGE_DIR", "CLOUD_RUN_PERSISTENT_DIR"):
        if path := os.getenv(env_var):
            return Path(path), "CONFIGURED_FILESYSTEM"
    if os.getenv("K_SERVICE"):
        return Path(tempfile.gettempdir()) / "supra-agentic", "INSTANCE_EPHEMERAL"
    if os.name == "nt":
        root = Path(os.getenv("LOCALAPPDATA", tempfile.gettempdir()))
        return root / "SUPRA-Agentic", "LOCAL_FILESYSTEM"
    return Path.home() / ".supra" / "projects", "LOCAL_FILESYSTEM"


@contextmanager
def _project_creation_lock(directory: Path) -> Iterator[None]:
    """Serialize publication among cooperating local processes.

    Keep the F49 sidecar stable (never unlink it). F55 holds this same lock
    across the durable comparison and replacement. This is not a distributed
    lock and does not protect against writers that ignore the protocol.
    """
    with (directory / ".project-create.lock").open("a+b") as stream:
        if sys.platform == "win32":
            import msvcrt

            # Byte-range locks may extend beyond EOF; no pre-lock write.
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _decode_project(raw: bytes, project_id: str) -> ProjectPosture:
    """One strict decoder for cold reads, strict reads and cache diagnostics."""
    def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise json.JSONDecodeError("duplicate project key", "", 0)
            result[key] = value
        return result

    def reject_constant(value: str) -> Any:
        raise json.JSONDecodeError("nonfinite project value", "", 0)

    def finite_float(value: str) -> float:
        number = float(value)
        if not float("-inf") < number < float("inf"):
            reject_constant(value)
        return number

    data = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_pairs,
                      parse_constant=reject_constant, parse_float=finite_float)
    posture = ProjectPosture.model_validate(data)
    if posture.project_id != project_id:
        raise ProjectStateLoadError(project_id, "ProjectIdentityMismatch")
    return posture


class ProjectStateManager:
    """Manage project lifecycles with locked filesystem persistence."""

    def __init__(self, storage_dir: Path | str | None = None) -> None:
        self._lock = threading.RLock()
        self._projects: dict[str, ProjectPosture] = {}
        # Raw bytes observed when loading/committing, NOT the normalized model
        # or a later GET. None digest is reserved exclusively for creation.
        self._write_bases: dict[str, tuple[Path, str | None]] = {}
        self._write_lock_directory: Path | None = None
        self._last_list_load_errors: list[dict[str, str]] = []
        self.storage_dir, self.storage_mode = _get_storage_configuration(storage_dir)
        self.storage_dir.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def _write_transaction(self) -> Iterator[None]:
        """Use the same lock order (manager, filesystem) for every publication.

        Creation retains the lock even before the first persist, and nested
        persistence on that manager must not reacquire the OS byte-range lock.
        """
        with self._lock:
            directory = self.storage_dir.resolve()
            if self._write_lock_directory is not None:
                if directory != self._write_lock_directory:
                    raise StaleProjectSnapshotError("project storage changed during publication")
                yield
                return
            with _project_creation_lock(directory):
                self._write_lock_directory = directory
                try:
                    yield
                finally:
                    self._write_lock_directory = None

    def _project_path(self, project_id: str) -> Path:
        return self.storage_dir.resolve() / f"{_validate_project_id(project_id)}.json"

    def _assert_write_base(self, project_id: str) -> Path:
        """Reject missing, foreign, modified or unobserved durable state.

        The commit-time call is inside the shared filesystem lock. A separate
        early check protects no-write replays and stale producer snapshots.
        A conflict deliberately does not rebase or retry an obsolete intent.
        """
        target = self._project_path(project_id)
        if self._write_lock_directory is not None and target.parent != self._write_lock_directory:
            raise StaleProjectSnapshotError("project storage changed during publication")
        base = self._write_bases.get(project_id)
        if base is None or base[0] != target:
            raise StaleProjectSnapshotError("project has no observed durable write base")
        if base[1] is None:
            if os.path.lexists(target):
                raise DuplicateProjectError(f"project_id {project_id!r} already exists")
            return target
        try:
            if target.is_symlink() or not target.is_file():
                raise OSError("project artifact missing or not a regular file")
            current_digest = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError as exc:
            raise StaleProjectSnapshotError("durable project write base unavailable") from exc
        if current_digest != base[1]:
            raise StaleProjectSnapshotError("durable project changed before commit")
        return target

    def create_project(
        self,
        objective: str,
        project_id: str | None = None,
        *,
        criba_dossier_receipt: dict[str, Any] | None = None,
    ) -> ProjectPosture:
        """Create a new project session in RECEIVED stage."""
        pid = (
            _validate_project_id(project_id)
            if project_id is not None else f"proj-{uuid.uuid4().hex[:8]}"
        )
        with self._write_transaction():
            # A dangling symlink or other existing directory entry is not
            # permission to overwrite an identity.
            if pid in self._projects or os.path.lexists(self.storage_dir / f"{pid}.json"):
                raise DuplicateProjectError(f"project_id {pid!r} already exists")
            now = time.time()
            posture = ProjectPosture(
                project_id=pid,
                objective=objective.strip(),
                stage=TaskmasterStage.RECEIVED,
                created_at=now,
                updated_at=now,
                criba_dossier_receipt=criba_dossier_receipt,
                checkpoints=[
                    CheckpointRecord(
                        stage=TaskmasterStage.RECEIVED,
                        title="Project Initialized",
                        evidence_summary=f"Objective registered: '{objective[:100]}...'",
                        actor="system:session_manager",
                    )
                ],
            )
            self._projects[pid] = posture
            self._write_bases[pid] = (self._project_path(pid), None)
            self._persist_transition_or_rollback(pid, None)
            return posture

    def get_project(self, project_id: str) -> ProjectPosture | None:
        """Retrieve a project state by ID.

        Compatibility wrapper: callers that do not care about provenance keep
        this signature. ``get_project_with_provenance`` is the same read plus
        the two facts the wrapper used to assert on its behalf.
        """
        posture, _source, _artifact, _error_kind = self.get_project_with_provenance(project_id)
        return posture

    @staticmethod
    def _snapshot_fingerprint(posture: ProjectPosture) -> str:
        # Include the entire state (including checkpoint history) rather than
        # just candidate ID/content or updated_at. Identical-content revisions
        # and A -> B -> A are still distinct transitions. Reject non-finite
        # inputs rather than giving corrupted JSON a usable commit token.
        raw = json.dumps(
            posture.model_dump(), sort_keys=True, ensure_ascii=True, allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def get_project_snapshot(self, project_id: str) -> tuple[ProjectPosture, str]:
        """Capture detached producer inputs and a same-manager commit token."""
        with self._lock:
            snapshot = self._get_required_project(project_id).model_copy(deep=True)
            return snapshot, self._snapshot_fingerprint(snapshot)

    def _require_snapshot(self, posture: ProjectPosture, expected_snapshot: str | None) -> None:
        # None is retained for legacy direct in-process mutator callers.
        # Production read/compute/write tools always supply their captured token.
        if expected_snapshot is not None and (
            expected_snapshot != self._snapshot_fingerprint(posture)
        ):
            raise StaleProjectSnapshotError("project snapshot changed before commit")

    def get_project_with_provenance(
        self, project_id: str, *, artifact_only: bool = False
    ) -> tuple[ProjectPosture | None, str, str, str | None]:
        """Retrieve a project state and declare where it actually came from.

        artifact_only reads the file without changing the live cache. A
        divergent cached project cannot authenticate a fresh planning receipt.

        M3 decision on the limitation K1 declared: the in-process cache is
        sound, the label was not. A cache hit is a real, correct answer, but it
        is not read from the durable copy, so it must not be published as
        ``PERSISTED_STATE``. The artifact verdict travels with the answer
        instead of replacing it, because refusing to serve a correct posture
        because its duplicate is unverifiable would throw away true state.

        Reproduced by execution against the real server before this change:
        a live read of a project whose artifact had been corrupted returned
        200 with ``status_source=PERSISTED_STATE`` and an empty
        ``storage_errors``, and only the process restart turned it into 500.
        """
        with self._lock:
            _validate_project_id(project_id)
            p_file = self._project_path(project_id)
            cached = self._projects.get(project_id)

            if cached is not None and not artifact_only:
                artifact_status, error_kind = self._classify_artifact(p_file, cached)
                return (
                    cached,
                    PROVENANCE_MEMORY_CACHE,
                    artifact_status,
                    error_kind,
                )

            if os.path.lexists(p_file):
                try:
                    if p_file.is_symlink() or not p_file.is_file():
                        raise OSError("project artifact is not a regular file")
                    raw = p_file.read_bytes()
                    posture = _decode_project(raw, project_id)
                except ProjectStateLoadError:
                    raise
                except Exception as exc:
                    error_type = type(exc).__name__
                    logger.error(
                        "Failed to load project %s from disk (%s)",
                        project_id,
                        error_type,
                    )
                    raise ProjectStateLoadError(project_id, error_type) from exc
                if artifact_only:
                    if cached is not None and posture != cached:
                        return None, PROVENANCE_ARTIFACT, ARTIFACT_DIVERGES, None
                else:
                    self._projects[project_id] = posture
                    self._write_bases[project_id] = (p_file, hashlib.sha256(raw).hexdigest())
                return posture, PROVENANCE_ARTIFACT, ARTIFACT_VERIFIED, None
            return None, PROVENANCE_ARTIFACT, ARTIFACT_MISSING, None

    def get_project_for_durable_read(self, project_id: str) -> ProjectPosture | None:
        """Require a real durable snapshot for replay and dossier export.

        Missing cold IDs may be created. A cached ID with a missing artifact,
        or a divergent cache, is instead a conflict; do not silently replay,
        recreate, evict or adopt another process's write base. The ordinary
        diagnostic GET remains available with its explicit provenance.
        """
        with self._lock:
            posture, source, artifact, _error = self.get_project_with_provenance(
                project_id, artifact_only=True
            )
            if artifact == ARTIFACT_MISSING and project_id not in self._projects:
                return None
            if (
                posture is None
                or source != PROVENANCE_ARTIFACT
                or artifact != ARTIFACT_VERIFIED
            ):
                raise StaleProjectSnapshotError("durable project unavailable or divergent")
            return posture

    def _classify_artifact(
        self, p_file: Path, cached: ProjectPosture
    ) -> tuple[str, str | None]:
        """Report what the durable copy says about a memory-served posture.

        Never raises: this describes the duplicate of an answer already being
        served, and failing here would turn a healthy read into an error.
        """
        if not os.path.lexists(p_file):
            return ARTIFACT_MISSING, None
        try:
            if p_file.is_symlink() or not p_file.is_file():
                raise OSError("project artifact is not a regular file")
            on_disk = _decode_project(p_file.read_bytes(), cached.project_id)
        except Exception as exc:  # noqa: BLE001 — invalid persisted model is not trusted
            error_kind = exc.kind if isinstance(exc, ProjectStateLoadError) else _persisted_error_kind(type(exc).__name__)
            logger.error(
                "Cached project %s has an unreadable or incompatible artifact (%s)",
                cached.project_id,
                type(exc).__name__,
            )
            return ARTIFACT_UNVERIFIABLE, error_kind
        return (
            ARTIFACT_MATCHES_CACHE if on_disk == cached else ARTIFACT_DIVERGES,
            None,
        )

    @staticmethod
    def _invalidate_candidate_authority(p: ProjectPosture) -> None:
        """Revoke current accreditation without deleting execution history."""
        if p.verification is not None:
            p.verification_observation = p.verification.model_copy(deep=True)
        p.verification = None
        p.candidate_revision = f"revision-{uuid.uuid4().hex}"
        # Keep generation monotonic. An old result must not reacquire authority
        # if the same candidate ID/content is later selected again.
        p.restricted_execution_attempt_id = None
        for result in p.restricted_execution_results:
            result.identity_bound = False
        if p.final_output is not None:
            output = dict(p.final_output)
            output["workflow_status"] = "EVIDENCE_INVALIDATED"
            output["verification_verdict"] = "NOT_EVALUATED"
            output["restricted_execution_status"] = (
                "UNBOUND" if p.restricted_execution_results else "NOT_RUN"
            )
            output["restricted_execution_identity_bound"] = False
            output["derived_execution_state_revalidated"] = True
            p.final_output = output
        p.error_message = None

    def update_decomposition(
        self, project_id: str, decomp: StructuredDecomposition
    ) -> ProjectPosture:
        """Store decomposition and advance stage to STRUCTURED."""
        with self._lock:
            p = self._get_required_project(project_id)
            before = p.model_copy(deep=True)
            p.decomposition = decomp.model_copy(deep=True)
            p.candidates = []
            p.selected_candidate = None
            self._invalidate_candidate_authority(p)
            p.stage = TaskmasterStage.STRUCTURED
            p.updated_at = time.time()
            p.checkpoints.append(
                CheckpointRecord(
                    stage=TaskmasterStage.STRUCTURED,
                    title="Objective Structured",
                    evidence_summary=f"Decomposed into {len(decomp.invariants)} invariants, {len(decomp.mutable_assumptions)} mutable assumptions, and {len(decomp.subtasks)} subtasks.",
                    actor="agent:supra:decompose",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p

    def add_candidates(
        self, project_id: str, candidates: list[StrategyCandidate], select_best: bool = True,
        *, expected_snapshot: str | None = None,
    ) -> ProjectPosture:
        """Store strategy candidates and advance stage to STRATIFIED."""
        with self._lock:
            p = self._get_required_project(project_id)
            self._require_snapshot(p, expected_snapshot)
            before = p.model_copy(deep=True)
            candidate_ids = [candidate.candidate_id for candidate in candidates]
            if len(set(candidate_ids)) != len(candidate_ids):
                raise ValueError("duplicate candidate_id values are not allowed")
            # The incoming collection is not a trusted selection authority.
            # Copy before changing flags so a failed write cannot mutate callers.
            p.candidates = [candidate.model_copy(deep=True) for candidate in candidates]
            for candidate in p.candidates:
                candidate.is_selected = False
            p.selected_candidate = None
            self._invalidate_candidate_authority(p)
            if select_best and p.candidates:
                # Select candidate with highest combined feasibility + divergence score
                best = max(
                    p.candidates, key=lambda c: c.feasibility_score * 0.6 + c.divergence_score * 0.4
                )
                best.is_selected = True
                p.selected_candidate = best
            p.stage = TaskmasterStage.STRATIFIED
            p.updated_at = time.time()
            sel_name = p.selected_candidate.pathway_name if p.selected_candidate else "None"
            p.checkpoints.append(
                CheckpointRecord(
                    stage=TaskmasterStage.STRATIFIED,
                    title="Strategies Synthesized",
                    evidence_summary=f"Generated {len(candidates)} strategic candidates. Selected primary pathway: '{sel_name}'.",
                    actor="agent:supra:strategy",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p.model_copy(deep=True) if expected_snapshot is not None else p

    def record_verification(
        self, project_id: str, report: VerificationReport, *, expected_snapshot: str | None = None,
    ) -> ProjectPosture:
        """Store verification report."""
        with self._lock:
            p = self._get_required_project(project_id)
            self._require_snapshot(p, expected_snapshot)
            before = p.model_copy(deep=True)
            report = report.model_copy(deep=True)
            # Even legacy non-positive observations must be JSON-serializable
            # without replacing non-finite numbers with null on persistence.
            serialized_report = json.dumps(report.model_dump(), sort_keys=True, allow_nan=False)
            if (
                report.verdict == "PASS"
                and (
                    p.selected_candidate is None
                    or report.candidate_id != p.selected_candidate.candidate_id
                    or sum(
                        candidate.candidate_id == p.selected_candidate.candidate_id
                        for candidate in p.candidates
                    ) != 1
                    or p.selected_candidate not in p.candidates
                )
            ):
                raise ValueError("verification PASS must bind the persisted selected candidate")
            # A newly evaluated report replaces the provenance of the earlier
            # delivery, even if both verdicts are PASS. Do not leave the old
            # completion/checksum current after changing its cited report.
            bound_required = report.verification_binding is not None or report.verdict in {
                "PASS", "CONDITIONAL_PASS",
            }
            if p.verification is not None and p.verification.report_id == report.report_id:
                old = json.dumps(p.verification.model_dump(), sort_keys=True, allow_nan=False)
                if old != serialized_report:
                    raise ValueError("verification report_id conflict")
                if bound_required and not verification_binding_matches(p, report):
                    raise ValueError("verification binding does not match current candidate revision and report")
                return p.model_copy(deep=True) if expected_snapshot is not None else p
            if bound_required and not verification_binding_matches(p, report, next_generation=True):
                raise ValueError("verification binding does not match next generation and current candidate revision")
            if p.verification_generation >= MAX_SAFE_ATTEMPT_GENERATION:
                raise ValueError("verification generation exhausted JavaScript-safe integer range")
            p.verification_generation += 1
            p.verification = report
            if p.stage is TaskmasterStage.COMPLETED:
                current_execution = current_authoritative_execution(p)
                p.stage = (
                    TaskmasterStage.RESTRICTED_EXECUTION_VERIFIED
                    if current_execution
                    and current_execution.passed
                    and current_execution.identity_bound
                    else TaskmasterStage.STRATIFIED
                    if p.selected_candidate is not None
                    else TaskmasterStage.STRUCTURED
                    if p.decomposition is not None
                    else TaskmasterStage.RECEIVED
                )
                if p.final_output is not None:
                    output = dict(p.final_output)
                    output["workflow_status"] = "EVIDENCE_INVALIDATED"
                    output["verification_verdict"] = report.verdict
                    p.final_output = output
            p.updated_at = time.time()
            p.checkpoints.append(
                CheckpointRecord(
                    stage=p.stage,
                    title="Strategy Coverage Evaluated",
                    evidence_summary=(
                        f"Coverage verdict: {report.verdict}; "
                        f"coverage fraction: {report.confidence_score:.2f}; "
                        f"scope: {report.verification_scope}; "
                        "not deployed-system or scientific validation."
                    ),
                    actor="agent:supra:verifier",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p.model_copy(deep=True) if expected_snapshot is not None else p

    def issue_restricted_execution_attempt(
        self, project_id: str, *, expected_snapshot: str | None = None,
    ) -> tuple[str, int]:
        """Persist causal authority before restricted execution starts."""
        with self._lock:
            p = self._get_required_project(project_id)
            self._require_snapshot(p, expected_snapshot)
            before = p.model_copy(deep=True)
            if p.restricted_execution_generation >= MAX_SAFE_ATTEMPT_GENERATION:
                raise ValueError(
                    "restricted execution generation exhausted JavaScript-safe integer range"
                )
            p.restricted_execution_generation += 1
            p.restricted_execution_attempt_id = f"attempt-{uuid.uuid4().hex}"
            for result in p.restricted_execution_results:
                result.identity_bound = False
            if p.stage in {
                TaskmasterStage.RESTRICTED_EXECUTION_VERIFIED,
                TaskmasterStage.COMPLETED,
            }:
                p.stage = (
                    TaskmasterStage.STRATIFIED
                    if p.selected_candidate is not None
                    else TaskmasterStage.STRUCTURED
                    if p.decomposition is not None
                    else TaskmasterStage.RECEIVED
                )
            if p.final_output is not None:
                output = dict(p.final_output)
                output["restricted_execution_status"] = "PENDING"
                output["restricted_execution_identity_bound"] = False
                output["workflow_status"] = "EVIDENCE_INVALIDATED"
                p.final_output = output
            p.updated_at = time.time()
            self._persist_transition_or_rollback(project_id, before)
            return p.restricted_execution_attempt_id, p.restricted_execution_generation

    def record_restricted_execution(
        self, project_id: str, result: RestrictedExecutionResult, *, return_snapshot: bool = False,
    ) -> ProjectPosture:
        """Record trusted restricted execution without claiming process isolation."""
        with self._lock:
            p = self._get_required_project(project_id)
            result = result.model_copy(deep=True)
            authoritative_attempt = bool(
                result.attempt_id
                and result.attempt_id == p.restricted_execution_attempt_id
                and result.attempt_generation == p.restricted_execution_generation
            )
            expected = (
                candidate_execution_identity(p.selected_candidate)
                if p.selected_candidate is not None
                else None
            )
            identity_matches = bool(
                result.identity_bound
                and expected is not None
                and result.candidate_id == expected["candidate_id"]
                and result.mechanism_version == expected["mechanism_version"]
                and result.claim_id == expected["claim_id"]
                and is_sha256_version(result.protocol_version)
            )
            result.identity_bound = bool(identity_matches and authoritative_attempt)

            # One issued attempt names exactly one semantic execution event.
            # A second execution_id for the same attempt/generation is a
            # conflicting replay, not a newer authority-bearing result.
            if authoritative_attempt:
                for existing in p.restricted_execution_results:
                    same_attempt = (
                        existing.attempt_id == result.attempt_id
                        and existing.attempt_generation == result.attempt_generation
                    )
                    if same_attempt and existing.execution_id != result.execution_id:
                        raise ValueError(
                            "attempt result conflict: same attempt has multiple execution ids"
                        )

            # execution_id names one semantic execution event. Retries of the
            # same event are idempotent; reusing the id for different content
            # is a conflict and must never change which event is authoritative.
            semantic_result = result.model_dump(exclude={"timestamp", "identity_bound"})
            for existing in p.restricted_execution_results:
                if existing.execution_id != result.execution_id:
                    continue
                semantic_existing = existing.model_dump(exclude={"timestamp", "identity_bound"})
                if semantic_existing == semantic_result:
                    return p.model_copy(deep=True) if return_snapshot else p
                raise ValueError("execution_id conflict: same id has different semantic payload")

            # A server-issued attempt is a single causal execution slot. It may
            # produce at most one semantic result. Allowing a second execution_id
            # for the same attempt/generation would make arrival order decide the
            # authoritative outcome (FAIL->PASS or PASS->FAIL), defeating the
            # generation contract. Exact replay is already handled above.
            if result.attempt_id is not None and result.attempt_generation is not None:
                for existing in p.restricted_execution_results:
                    if (
                        existing.attempt_id == result.attempt_id
                        and existing.attempt_generation == result.attempt_generation
                    ):
                        raise ValueError(
                            "attempt result conflict: one issued attempt cannot have multiple execution results"
                        )

            before = p.model_copy(deep=True)
            p.restricted_execution_results.append(result)
            if not authoritative_attempt:
                p.updated_at = time.time()
                self._persist_transition_or_rollback(project_id, before)
                return p.model_copy(deep=True) if return_snapshot else p
            if p.stage is not TaskmasterStage.FAILED:
                if result.passed and identity_matches:
                    if p.stage is not TaskmasterStage.COMPLETED:
                        p.stage = TaskmasterStage.RESTRICTED_EXECUTION_VERIFIED
                elif p.selected_candidate is not None:
                    # The latest bound or unbound review replaces derived
                    # execution state; a failed review cannot preserve PASS or COMPLETED.
                    p.stage = TaskmasterStage.STRATIFIED
                elif p.stage is TaskmasterStage.COMPLETED:
                    p.stage = TaskmasterStage.RECEIVED
            if p.final_output is not None:
                output = dict(p.final_output)
                output["restricted_execution_identity_bound"] = result.identity_bound
                output["restricted_execution_status"] = (
                    "BOUND_PASS"
                    if result.passed and result.identity_bound
                    else "BOUND_FAIL"
                    if result.identity_bound
                    else "UNBOUND"
                )
                output["derived_execution_state_revalidated"] = True
                if not (result.passed and result.identity_bound):
                    output["workflow_status"] = "EVIDENCE_INVALIDATED"
                p.final_output = output
            p.updated_at = time.time()
            p.checkpoints.append(
                CheckpointRecord(
                    stage=p.stage,
                    title="Trusted Restricted Execution",
                    evidence_summary=(
                        f"Executed {result.action_type} in {result.duration_ms:.1f}ms. "
                        f"Passed: {result.passed}. Identity bound: {result.identity_bound}. "
                        "Process isolated: False. Scientific validation: False."
                    ),
                    actor="agent:supra:restricted-executor",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p.model_copy(deep=True) if return_snapshot else p

    def complete_project(
        self, project_id: str, final_output: dict[str, Any], *, expected_snapshot: str | None = None,
    ) -> ProjectPosture:
        """Mark workflow completion without implying verification or scientific proof."""
        with self._lock:
            p = self._get_required_project(project_id)
            self._require_snapshot(p, expected_snapshot)
            verification_pass = current_verification_pass(p)
            latest_execution = current_authoritative_execution(p)
            execution_pass = bool(
                latest_execution and latest_execution.passed and latest_execution.identity_bound
            )
            if not verification_pass or not execution_pass:
                raise ValueError(
                    "completion gate requires verification PASS and latest bound restricted execution PASS"
                )
            delivery = deepcopy(final_output)
            if "audit_sha256" in delivery:
                if not delivery_hash_matches(delivery):
                    raise ValueError("audit_sha256 does not match the submitted delivery")
                # Persist the JSON wire representation, not Python-only aliases
                # or tuple/list differences that would appear on restart.
                delivery = json.loads(json.dumps(delivery, sort_keys=True, allow_nan=False))
                if not delivery_hash_matches(delivery):
                    raise ValueError("audit_sha256 does not match canonical JSON delivery")
            before = p.model_copy(deep=True)
            p.final_output = delivery
            p.final_output_original = None
            p.capture_delivery_original()
            p.stage = TaskmasterStage.COMPLETED
            p.updated_at = time.time()
            verification_status = str(p.verification.verdict) if p.verification else "NOT_EVALUATED"
            execution_status = (
                "BOUND_PASS"
                if latest_execution and latest_execution.passed and latest_execution.identity_bound
                else "BOUND_FAIL"
                if latest_execution and latest_execution.identity_bound
                else "UNBOUND"
                if latest_execution
                else "NOT_RUN"
            )
            p.checkpoints.append(
                CheckpointRecord(
                    stage=TaskmasterStage.COMPLETED,
                    title="Taskmaster Workflow Complete",
                    evidence_summary=(
                        f"Workflow completed. Verification status: {verification_status}. "
                        f"Restricted execution status: {execution_status}. "
                        "Scientific validation: NOT_CLAIMED."
                    ),
                    actor="agent:supra:coordinator",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p.model_copy(deep=True) if expected_snapshot is not None else p

    def block_project(self, project_id: str, reason: str) -> ProjectPosture:
        """Persist an honest non-terminal outcome when completion gates are unmet."""
        with self._lock:
            p = self._get_required_project(project_id)
            before = p.model_copy(deep=True)
            p.stage = TaskmasterStage.BLOCKED
            p.error_message = None
            p.updated_at = time.time()
            p.checkpoints.append(
                CheckpointRecord(
                    stage=TaskmasterStage.BLOCKED,
                    title="Completion Gate Blocked",
                    evidence_summary=reason,
                    actor="system:completion_gate",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p

    def fail_project(self, project_id: str, error_message: str) -> ProjectPosture:
        """Mark project as FAILED."""
        with self._lock:
            p = self._get_required_project(project_id)
            before = p.model_copy(deep=True)
            p.error_message = error_message
            p.stage = TaskmasterStage.FAILED
            p.updated_at = time.time()
            p.checkpoints.append(
                CheckpointRecord(
                    stage=TaskmasterStage.FAILED,
                    title="Mission Aborted",
                    evidence_summary=f"Error encountered: {error_message}",
                    actor="system:safety_guard",
                )
            )
            self._persist_transition_or_rollback(project_id, before)
            return p

    def list_projects_with_errors(
        self, limit: int = 50
    ) -> tuple[list[ProjectPosture], list[dict[str, str]]]:
        """Return projects and storage errors from one locked filesystem snapshot.

        Every artifact on disk is classified, INCLUDING the ones already in
        the in-process cache. Skipping the cached ones (the previous behaviour)
        let a corrupt or deleted artifact disappear from ``storage_errors``
        while the process lived: reproduced by execution, the listing returned
        an empty error list for a project whose file was no longer valid JSON.
        The enumeration that reports storage health must not be the one thing
        that cannot see a storage fault.
        """
        with self._lock:
            load_errors: list[dict[str, str]] = []
            for p_file in self.storage_dir.glob("*.json"):
                pid = p_file.stem
                try:
                    _validate_project_id(pid)
                except ValueError:
                    logger.error("Ignoring project file with invalid storage id: %s", p_file.name)
                    load_errors.append(
                        {
                            "project_id": pid,
                            "error": "INVALID_PROJECT_FILENAME",
                            "kind": "INVALID_PROJECT_FILENAME",
                        }
                    )
                    continue
                cached = self._projects.get(pid)
                if cached is not None:
                    verdict, error_kind = self._classify_artifact(p_file, cached)
                    if verdict == ARTIFACT_UNVERIFIABLE:
                        load_errors.append(
                            {
                                "project_id": pid,
                                "error": "PERSISTED_STATE_CORRUPT_OR_INCOMPATIBLE",
                                "kind": error_kind or "UNREADABLE",
                            }
                        )
                    elif verdict == ARTIFACT_DIVERGES:
                        load_errors.append(
                            {
                                "project_id": pid,
                                "error": "PERSISTED_ARTIFACT_DIVERGES_FROM_CACHE",
                                "kind": "DIVERGES_FROM_CACHE",
                            }
                        )
                    elif verdict == ARTIFACT_MISSING:
                        load_errors.append(
                            {
                                "project_id": pid,
                                "error": "PERSISTED_ARTIFACT_MISSING",
                                "kind": "MISSING_ARTIFACT",
                            }
                        )
                    continue
                try:
                    self.get_project(pid)
                except ProjectStateLoadError as exc:
                    load_errors.append(
                        {
                            "project_id": pid,
                            "error": "PERSISTED_STATE_CORRUPT_OR_INCOMPATIBLE",
                            "kind": exc.kind,
                        }
                    )
            # A cached project whose artifact was deleted leaves no file to
            # glob, so it is checked explicitly instead of silently reported
            # as healthy.
            for pid in self._projects:
                if os.path.lexists(self._project_path(pid)):
                    continue
                load_errors.append(
                    {
                        "project_id": pid,
                        "error": "PERSISTED_ARTIFACT_MISSING",
                        "kind": "MISSING_ARTIFACT",
                    }
                )
            self._last_list_load_errors = [dict(item) for item in load_errors]
            items = list(self._projects.values())
            items.sort(key=lambda x: x.updated_at, reverse=True)
            project_snapshot = [item.model_copy(deep=True) for item in items[:limit]]
            return project_snapshot, [dict(item) for item in load_errors]

    def list_projects(self, limit: int = 50) -> list[ProjectPosture]:
        """Compatibility wrapper returning only the project snapshot."""
        projects, _load_errors = self.list_projects_with_errors(limit=limit)
        return projects

    @property
    def last_list_load_errors(self) -> list[dict[str, str]]:
        """Return sanitized errors from the most recent project listing."""
        with self._lock:
            return [dict(item) for item in self._last_list_load_errors]

    def _get_required_project(self, project_id: str) -> ProjectPosture:
        p = self.get_project(project_id)
        if not p:
            raise KeyError(f"Project '{project_id}' not found.")
        self._assert_write_base(project_id)
        return p

    def _persist_project(self, project_id: str) -> None:
        """Compare and publish under a stable shared lock (local filesystem)."""
        with self._write_transaction():
            self._persist_locked(project_id)

    def _persist_locked(self, project_id: str) -> None:
        p = self._projects.get(project_id)
        if not p or p.project_id != project_id:
            raise StaleProjectSnapshotError("project cache identity is missing or inconsistent")
        p_file = self._assert_write_base(project_id)
        tmp_path: Path | None = None
        try:
            p.refresh_delivery_view()
            # The reader (`get_project`) decodes strictly as UTF-8, so the writer
            # must not defer to the host locale: text mode without an explicit
            # encoding emits the ANSI code page on Windows and any project with
            # a non-ASCII field becomes unreadable after restart. newline="\n"
            # additionally keeps the artifact byte-identical across hosts.
            # Serialize to bytes once; the next CAS uses exactly what was
            # published, with no reread that could accidentally adopt a rival.
            # Do not add new on-disk fields to unsigned/absent deliveries.
            # Old readers forbid unknown posture fields. A signed historical
            # snapshot needs the new schema; rollback must preserve its data.
            excluded = (
                {"final_output_original", "final_output_integrity_status"}
                if p.final_output_original is None else set()
            )
            if p.candidate_revision is None:
                excluded.add("candidate_revision")
            if p.verification_generation == 0:
                excluded.add("verification_generation")
            if p.verification_observation is None:
                excluded.add("verification_observation")
            # A bound report needs the new reader; legacy non-positive
            # reports keep their existing wire shape where possible.
            exclusion_map: dict[str, Any] = {key: True for key in excluded}
            if p.verification is not None and p.verification.verification_binding is None:
                exclusion_map["verification"] = {"verification_binding"}
            payload = p.model_dump_json(indent=2, exclude=exclusion_map).encode("utf-8")
            next_base = (p_file, hashlib.sha256(payload).hexdigest())
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=p_file.parent, suffix=".tmp", delete=False,
            ) as tmp:
                # Record the path immediately; flush/fsync failures also clean up.
                tmp_path = Path(tmp.name)
                tmp.write(payload)
                tmp.flush()
                os.fsync(tmp.fileno())
            # Detect non-cooperating changes during staging where possible;
            # this is not protection against arbitrary OS writers/ABA backups.
            self._assert_write_base(project_id)
            tmp_path.replace(p_file)
            self._write_bases[project_id] = next_base
            tmp_path = None
        except (StaleProjectSnapshotError, DuplicateProjectError):
            raise
        except Exception as exc:
            error_type = type(exc).__name__
            logger.error(
                "Project persistence failed (%s); data-loss risk for project %s",
                error_type,
                project_id,
            )
            raise RuntimeError(
                f"Persistence failed for project {project_id} ({error_type})"
            ) from exc
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning("Unable to remove temporary project artifact")

    def _persist_transition_or_rollback(
        self, project_id: str, before: ProjectPosture | None
    ) -> None:
        """Rollback also restores instances already handed to callers."""
        try:
            self._persist_project(project_id)
        except Exception:
            if before is None:
                self._projects.pop(project_id, None)
                self._write_bases.pop(project_id, None)
            else:
                live = self._projects.get(project_id)
                if live is None:
                    self._projects[project_id] = before
                else:
                    live.__dict__.clear()
                    live.__dict__.update(before.__dict__)
                    live.__pydantic_fields_set__.clear()
                    live.__pydantic_fields_set__.update(before.__pydantic_fields_set__)
            raise


# Global Singleton Instance
state_manager = ProjectStateManager()
