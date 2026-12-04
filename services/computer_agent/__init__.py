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
from services.computer_agent.perception import (
    ContinuousPerceptionLoop,
    build_numbered_targets,
    compute_frame_hashes,
    encode_bounded_preview_data_url,
    render_set_of_mark_image,
)
from services.computer_agent.agent import (
    COMPUTER_NEXT_ACTION_SCHEMA,
    ComputerActionExecutionResult,
    ComputerAgent,
)

__all__ = [
    "BackendCapabilities",
    "COMPUTER_NEXT_ACTION_SCHEMA",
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
    "build_numbered_targets",
    "classify_computer_action_risk",
    "compute_frame_hashes",
    "detect_dangerous_computer_input",
    "encode_bounded_preview_data_url",
    "render_set_of_mark_image",
]
