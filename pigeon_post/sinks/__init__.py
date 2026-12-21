"""Pluggable downstream sinks for Pigeon Post."""

from .base import DeliverySink, SinkContext, get_sink, list_sinks, register_sink
from . import builtin  # noqa: F401  (registers built-in sinks and stubs)

__all__ = [
    "DeliverySink",
    "SinkContext",
    "get_sink",
    "list_sinks",
    "register_sink",
]
