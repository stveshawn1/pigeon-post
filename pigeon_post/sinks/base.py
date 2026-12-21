"""Pluggable downstream delivery sink contract for Pigeon Post.

Any built-in or user/agent-authored sink implements `DeliverySink`:
  - `render(payload, ctx)` turns a validated brief JSON into target-native output (dict, str, bytes).
  - `deliver(payload, ctx)` sends or writes that output (or returns a preview when `ctx.dry_run=True`).

Custom sinks can be loaded directly by file path (`--sink ./my_sink.py`) or placed
inside `PIGEON_POST_SINKS_DIR`, without modifying any core package files.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import importlib.util
import os
from pathlib import Path
from typing import Any


@dataclass
class SinkContext:
    mode: str = "daily"
    channel: str = "tech"
    date: str = ""
    idempotency_key: str = ""
    output_path: Path | None = None
    dry_run: bool = False
    skip_history: bool = False
    options: dict[str, Any] = field(default_factory=dict)


class DeliverySink:
    """Base class for all downstream delivery adapters."""

    name: str = "base"
    description: str = ""
    implemented: bool = True

    def render(self, payload: dict[str, Any], ctx: SinkContext) -> Any:
        raise NotImplementedError("Sink must implement render(payload, ctx)")

    def deliver(self, payload: dict[str, Any], ctx: SinkContext) -> dict[str, Any]:
        raise NotImplementedError("Sink must implement deliver(payload, ctx)")


_REGISTRY: dict[str, type[DeliverySink]] = {}


def register_sink(cls: type[DeliverySink]) -> type[DeliverySink]:
    if not cls.name or cls.name == "base":
        raise ValueError("DeliverySink subclass must define a non-empty `name`")
    _REGISTRY[cls.name] = cls
    return cls


def _discover_dir_sinks() -> None:
    sinks_dir = os.environ.get("PIGEON_POST_SINKS_DIR", "").strip()
    if not sinks_dir:
        return
    base = Path(sinks_dir).expanduser()
    if not base.is_dir():
        return
    for py_file in sorted(base.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        _load_sink_module(py_file)


def _load_sink_module(path: Path) -> type[DeliverySink] | None:
    spec = importlib.util.spec_from_file_location(f"pigeon_post_custom_sink_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load sink module from {path}")
    mod = importlib.util.module_from_spec(spec)
    before = set(_REGISTRY)
    spec.loader.exec_module(mod)
    added = set(_REGISTRY) - before
    if added:
        return _REGISTRY[sorted(added)[0]]
    # Fallback: look for a `Sink` attribute or first DeliverySink subclass in module
    if hasattr(mod, "Sink") and isinstance(mod.Sink, type) and issubclass(mod.Sink, DeliverySink):
        register_sink(mod.Sink)
        return mod.Sink
    for obj in vars(mod).values():
        if isinstance(obj, type) and issubclass(obj, DeliverySink) and obj is not DeliverySink:
            register_sink(obj)
            return obj
    return None


def get_sink(name_or_path: str) -> DeliverySink:
    """Resolve a sink by registered name or by path to a custom `.py` file."""
    _discover_dir_sinks()
    if name_or_path in _REGISTRY:
        return _REGISTRY[name_or_path]()
    candidate = Path(name_or_path).expanduser()
    if candidate.is_file() and candidate.suffix == ".py":
        cls = _load_sink_module(candidate)
        if cls is None:
            raise ValueError(f"No DeliverySink subclass found in {candidate}")
        return cls()
    available = ", ".join(sorted(_REGISTRY))
    raise KeyError(f"Unknown sink '{name_or_path}'. Available sinks: {available} (or pass a .py file path)")


def list_sinks() -> list[dict[str, Any]]:
    _discover_dir_sinks()
    return [
        {
            "name": cls.name,
            "implemented": cls.implemented,
            "description": cls.description,
        }
        for _, cls in sorted(_REGISTRY.items())
    ]
