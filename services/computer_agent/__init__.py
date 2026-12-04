"""Phase 6 Computer Agent package: continuous perception and hybrid UI/desktop control."""

from services.computer_agent.context import (
    ComputerActionRecord,
    ComputerEnvironmentContext,
    ExpectedEnvironmentState,
    InferredEnvironmentState,
    ObservationFrame,
    ObservedEnvironmentState,
)
from services.computer_agent.backends import (
    BackendCapabilities,
    DesktopWin32Backend,
    PlaywrightDomBackend,
    WindowsUiaBackend,
    classify_computer_action_risk,
    detect_dangerous_computer_input,
)
from services.computer_agent.perception import ContinuousPerceptionLoop, compute_frame_hashes
from services.computer_agent.agent import (
    ComputerActionExecutionResult,
    ComputerAgent,
)

__all__ = [
    "BackendCapabilities",
    "ComputerActionExecutionResult",
    "ComputerActionRecord",
    "ComputerAgent",
    "ComputerEnvironmentContext",
    "ContinuousPerceptionLoop",
    "DesktopWin32Backend",
    "ExpectedEnvironmentState",
    "InferredEnvironmentState",
    "ObservationFrame",
    "ObservedEnvironmentState",
    "PlaywrightDomBackend",
    "WindowsUiaBackend",
    "classify_computer_action_risk",
    "compute_frame_hashes",
    "detect_dangerous_computer_input",
]
