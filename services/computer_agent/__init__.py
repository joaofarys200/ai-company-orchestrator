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
    CdpBrowserBackend,
    DesktopWin32Backend,
    PlaywrightDomBackend,
    WindowsUiaBackend,
    classify_computer_action_risk,
    detect_dangerous_computer_input,
    extract_uia_query_terms,
    validate_cdp_loopback_url,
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
    detect_screen_prompt_injection,
    sanitize_untrusted_screen_text,
    validate_planned_action_against_goal,
)

__all__ = [
    "BackendCapabilities",
    "COMPUTER_NEXT_ACTION_SCHEMA",
    "CdpBrowserBackend",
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
    "detect_screen_prompt_injection",
    "encode_bounded_preview_data_url",
    "extract_uia_query_terms",
    "render_set_of_mark_image",
    "sanitize_untrusted_screen_text",
    "validate_cdp_loopback_url",
    "validate_planned_action_against_goal",
]
