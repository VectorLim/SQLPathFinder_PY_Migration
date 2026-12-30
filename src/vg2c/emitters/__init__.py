"""Import each built-in module once to register its concrete translators."""

from . import actions, control, files, query, reports, scripts
from .translator import Translator

__all__ = ["Translator", "actions", "control", "files", "query", "reports", "scripts"]
