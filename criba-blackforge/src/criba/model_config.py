"""Persistent local-model profiles shared by CRIBA and BLACKFORGE.

The configuration deliberately stores no API secrets.  Both desktop
executables read the same JSON file from the user's application-data folder,
so a GGUF profile configured in either interface is immediately available to
the other one.
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

from .profile_paths import profile_root

BackendKind = Literal["llama_cpp", "ollama"]
ReasoningLevel = Literal["fast", "balanced", "deep"]


def _text(value: Any, default: str, *, limit: int) -> str:
    """Return bounded JSON text without coercing containers into strings."""

    if not isinstance(value, str):
        return default
    cleaned = value.strip()
    return (cleaned or default)[:limit]


def _bounded_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool):
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return max(minimum, min(maximum, parsed))


def _bounded_float(value: Any, default: float, minimum: float, maximum: float) -> float:
    if isinstance(value, bool):
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(minimum, min(maximum, parsed))


def model_config_path() -> Path:
    """Return the overrideable, user-writable model configuration path."""

    override = os.environ.get("CRIBA_MODEL_CONFIG")
    if override:
        return Path(override).expanduser().absolute()
    return profile_root() / "models.json"


@dataclass
class ModelProfile:
    """One local inference profile selectable by both desktop applications."""

    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    name: str = "Modelo GGUF local"
    backend: BackendKind = "llama_cpp"
    endpoint: str = "http://127.0.0.1:8080"
    model: str = "criba-local"
    gguf_path: str = ""
    server_path: str = ""
    auto_start: bool = True
    reasoning: ReasoningLevel = "balanced"
    context_size: int = 8192
    # -1 delegates GPU offload sizing to current llama.cpp (its default is auto).
    gpu_layers: int = -1
    temperature: float = 0.45
    max_output_tokens: int = 2400
    timeout: float = 300.0
    parallel_slots: int = 1

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> ModelProfile:
        """Load a profile defensively, ignoring unknown future fields."""

        defaults = cls()
        backend = raw.get("backend")
        reasoning = raw.get("reasoning")
        identifier = _text(raw.get("id"), "", limit=120) or str(uuid.uuid4())
        return cls(
            id=identifier,
            name=_text(raw.get("name"), defaults.name, limit=120),
            backend=backend if backend in {"llama_cpp", "ollama"} else "llama_cpp",
            endpoint=_text(raw.get("endpoint"), defaults.endpoint, limit=2048),
            model=_text(raw.get("model"), defaults.model, limit=240),
            gguf_path=_text(raw.get("gguf_path"), "", limit=32_767),
            server_path=_text(raw.get("server_path"), "", limit=32_767),
            auto_start=(
                raw["auto_start"]
                if isinstance(raw.get("auto_start"), bool)
                else defaults.auto_start
            ),
            reasoning=(
                reasoning if reasoning in {"fast", "balanced", "deep"} else "balanced"
            ),
            context_size=_bounded_int(
                raw.get("context_size"), defaults.context_size, 2048, 131072
            ),
            gpu_layers=_bounded_int(
                raw.get("gpu_layers"), defaults.gpu_layers, -1, 999
            ),
            temperature=_bounded_float(
                raw.get("temperature"), defaults.temperature, 0.0, 1.5
            ),
            max_output_tokens=_bounded_int(
                raw.get("max_output_tokens"),
                defaults.max_output_tokens,
                256,
                16384,
            ),
            timeout=_bounded_float(raw.get("timeout"), defaults.timeout, 5.0, 1800.0),
            parallel_slots=_bounded_int(raw.get("parallel_slots"), 1, 1, 16),
        )


@dataclass
class ModelSettings:
    """Collection of profiles plus the currently active generation choice."""

    schema_version: int = 1
    enabled: bool = False
    active_profile_id: str = ""
    profiles: list[ModelProfile] = field(default_factory=list)

    def active_profile(self) -> ModelProfile | None:
        """Return the active profile, falling back to the first profile."""

        if not self.profiles:
            return None
        for profile in self.profiles:
            if profile.id == self.active_profile_id:
                return profile
        return self.profiles[0]

    def to_dict(self) -> dict[str, Any]:
        """Serialize the settings without runtime-only state."""

        return {
            "schema_version": self.schema_version,
            "enabled": self.enabled,
            "active_profile_id": self.active_profile_id,
            "profiles": [asdict(profile) for profile in self.profiles],
        }


def default_model_settings() -> ModelSettings:
    """Return a safe disabled configuration with one editable GGUF profile."""

    profile = ModelProfile()
    return ModelSettings(active_profile_id=profile.id, profiles=[profile])


def load_model_settings_bytes(raw_bytes: bytes | None) -> ModelSettings:
    """Decode one captured file snapshot without reopening any path.

    The reader remains intentionally tolerant. Callers intending to WRITE
    must first enforce the strict, lossless schema check independently.
    """
    if raw_bytes is None:
        return default_model_settings()

    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicated model configuration JSON key")
            obj[key] = value
        return obj

    def reject_nonfinite(value: str) -> Any:
        raise ValueError(f"nonfinite model configuration JSON constant: {value}")

    try:
        raw = json.loads(
            raw_bytes.decode("utf-8"),
            object_pairs_hook=unique_object,
            parse_constant=reject_nonfinite,
        )
        if not isinstance(raw, dict):
            raise TypeError("La configuración de modelos debe ser un objeto JSON.")
        # Keep missing schema_version readable for legacy profiles, but
        # NEVER enable a future, boolean or malformed explicit schema.
        if "schema_version" in raw and (
            type(raw["schema_version"]) is not int or raw["schema_version"] != 1
        ):
            return default_model_settings()
        profiles_raw = raw.get("profiles", [])
        profiles: list[ModelProfile] = []
        seen_ids: set[str] = set()
        for item in profiles_raw:
            if not isinstance(item, dict):
                continue
            profile = ModelProfile.from_dict(item)
            if profile.id in seen_ids:
                profile.id = str(uuid.uuid4())
            seen_ids.add(profile.id)
            profiles.append(profile)
        if not profiles:
            return default_model_settings()
        # Preserve and repair legacy profiles for editing, but do not RUN
        # from ambiguous IDs that the tolerant loader had to normalize.
        ids_in_file = [
            item.get("id") if isinstance(item, dict) else None
            for item in profiles_raw
        ]
        exact_ids = (
            len(ids_in_file) == len(profiles)
            and all(
                isinstance(ident, str)
                and bool(ident)
                and ident == ident.strip()
                and len(ident) <= 120
                for ident in ids_in_file
            )
            and len(set(ids_in_file)) == len(ids_in_file)
        )
        enabled = (
            raw["enabled"]
            if isinstance(raw.get("enabled"), bool) and exact_ids
            else False
        )
        selected_raw = raw.get("active_profile_id")
        selected = _text(selected_raw, "", limit=120)
        if enabled and (
            not isinstance(selected_raw, str)
            or selected_raw != selected
            or selected not in {profile.id for profile in profiles}
        ):
            # Never substitute the FIRST model for an unknown intended model
            # when generation is enabled; it could be another GGUF/provider.
            return default_model_settings()
        settings = ModelSettings(
            schema_version=_bounded_int(raw.get("schema_version"), 1, 1, 1),
            enabled=enabled,
            active_profile_id=selected,
            profiles=profiles,
        )
        active = settings.active_profile()
        if active is not None:
            settings.active_profile_id = active.id
        return settings
    except (ValueError, TypeError, UnicodeError):
        return default_model_settings()


def load_model_settings(path: Path | None = None) -> ModelSettings:
    """Load settings; malformed or missing files degrade to disabled defaults."""
    target = path or model_config_path()
    try:
        return load_model_settings_bytes(target.read_bytes())
    except OSError:
        return default_model_settings()


class ModelSettingsConflictError(OSError):
    """The file no longer matches the snapshot approved by the caller."""


class _UnconditionalWrite:
    pass


_UNCONDITIONAL_WRITE = _UnconditionalWrite()
_SETTINGS_PUBLISH_LOCK = threading.Lock()
_REPLACE_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.16)


@contextmanager
def _settings_publish_lock(target: Path) -> Iterator[None]:
    """Stable local sidecar; never unlink it while any writer can use it."""
    sidecar = target.with_name(f".{target.name}.lock")
    with _SETTINGS_PUBLISH_LOCK:
        if sidecar.is_symlink():
            raise OSError("model settings lock is a symlink")
        with sidecar.open("a+b") as stream:
            if sys.platform == "win32":
                import msvcrt

                # Byte-range locks may extend beyond EOF, including new files.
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


def _check_settings_base(target: Path, expected_bytes: bytes | None | _UnconditionalWrite) -> None:
    if target.is_symlink():
        raise OSError("model settings destination changed to symlink")
    if expected_bytes is _UNCONDITIONAL_WRITE:
        return
    try:
        with target.open("rb") as stream:
            current = stream.read(1_048_577)
        if len(current) > 1_048_576:
            raise ModelSettingsConflictError("La configuración cambió o excede 1 MiB.")
    except FileNotFoundError:
        current = None
    if target.is_symlink() or current != expected_bytes:
        raise ModelSettingsConflictError("La configuración cambió; vuelve a abrir el editor.")


def _publish_settings(temporary: Path, target: Path,
                      expected_bytes: bytes | None | _UnconditionalWrite) -> None:
    with _settings_publish_lock(target):
        for delay in (*_REPLACE_RETRY_DELAYS, None):
            # Recheck on retries too; never turn a stale approval into a retry
            # of the newly observed file. Noncooperating writers are outside
            # the lock protocol and may still race after this comparison.
            _check_settings_base(target, expected_bytes)
            try:
                os.replace(temporary, target)
                return
            except PermissionError as exc:
                # Windows sharing/access/lock errors may be transient. Do not
                # retry other errors, remove the target, or weaken atomicity.
                if delay is None or getattr(exc, "winerror", None) not in {5, 32, 33}:
                    raise
                time.sleep(delay)


def save_model_settings(
    settings: ModelSettings, path: Path | None = None, *,
    expected_bytes: bytes | None | _UnconditionalWrite = _UNCONDITIONAL_WRITE,
) -> Path:
    """Publish a unique staged file under the shared local writer lock.

    UI callers must supply the exact approved snapshot (None means absent).
    Omitted expected_bytes retains explicit last-writer-wins compatibility
    for existing direct callers. This is not a distributed lock, and byte
    equality cannot detect an external A -> B -> A restore of identical bytes.
    """
    if (expected_bytes is not _UNCONDITIONAL_WRITE and expected_bytes is not None
            and not isinstance(expected_bytes, bytes)):
        raise TypeError("expected_bytes must be bytes or None")
    target = path or model_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    # Do not silently replace a symlink which might point to another model
    # configuration. Users must explicitly choose the real destination path.
    if target.is_symlink():
        raise OSError("model settings destination is a symlink")
    # JSON specification forbids NaN/Infinity. Reject malformed in-memory
    # numeric settings before creating any temporary or replacing a valid file.
    payload = json.dumps(
        settings.to_dict(), ensure_ascii=False, indent=2, allow_nan=False,
    )
    descriptor, filename = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent,
    )
    temporary = Path(filename)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _publish_settings(temporary, target, expected_bytes)
    finally:
        # Do not remove another writer's temp, only our own. After replace,
        # this path no longer exists. Preserve the previous target on failure.
        temporary.unlink(missing_ok=True)
    return target


def active_model_label(settings: ModelSettings | None = None) -> str:
    """Return a concise label suitable for GUI status areas."""

    current = settings or load_model_settings()
    profile = current.active_profile()
    if not current.enabled or profile is None:
        return "Determinista"
    return f"{profile.name} · {profile.reasoning}"
