"""MemoryMesh: conflict-aware, bitemporal long-term memory for AI agents."""

from .engine import EngineConfig, decide
from .memory import MemoryMesh
from .models import Action, Observation, SlotRef, Status

__all__ = ["MemoryMesh", "EngineConfig", "decide", "Observation", "SlotRef", "Status", "Action"]
__version__ = "0.12.0"  # x-release-please-version
