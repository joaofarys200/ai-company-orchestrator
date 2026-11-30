from __future__ import annotations

import re
from typing import Any, Mapping, TypedDict


class WsMessage(TypedDict, total=False):
    type: str
    content: str
    sender: str
    role: str
    audio: str
    value: str
    filename: str
    card_id: str
    status: str
    action: str
    theme: str
    result: str
    running: bool
    data: Any


SERVER_MESSAGE_TYPES = {
    "system",
    "chat",
    "state",
    "voice_status",
    "file",
    "kanban",
    "template_changed",
    "arena_update",
    "project_output",
    "project_status",
    "complete",
    "notes_list",
    "note_content",
    "note_saved",
    "vault_diagnostics",
    "note_quality_audit",
    "note_enrichment_result",
    "note_rollback_result",
    "queue_worker_status",
    "improvement_batch_result",
    "rules_list",
    "rules_updated",
    "architecture_list",
    "architecture_updated",
    "decisions_list",
    "decisions_updated",
    "planner_state",
    "ast_state",
    "projects_list",
    "project_context",
    "project_file_save_result",
    "project_deleted",
    "project_delete_error",
    "project_file_deleted",
    "project_file_delete_error",
    "project_references",
    "semantic_results",
    "coding_session",
    "mission_list",
    "mission_snapshot",
    "mission_event",
    "mission_deleted",
    "ui",
    "ui_action",
    "ui_theme",
    "sandbox_status",
    "lecture_status",
    "lecture_status_response",
    "lecture_history",
    "lecture_history_response",
    "lecture_started",
    "lecture_recording_started",
    "lecture_session_update",
    "lecture_transcribing_started",
    "lecture_synthesis_completed",
    "lecture_audio_level",
    "lecture_lesson_generated",
    "lecture_quiz_evaluated",
    # Study Experience
    "study_documents_list",
    "study_document_details",
    "study_document_processing",
    "study_document_ready",
    "study_document_failed",
    "study_progress_updated",
    "study_contextual_assist_result",
    "study_ask_paper_result",
    "study_summary_ready",
    "study_notes_ready",
    "study_knowledge_saved",
    "study_quiz_ready",
    "study_quiz_evaluated",
    "study_flashcards_list",
    "study_flashcard_reviewed",
    "study_note_added",
    "study_highlight_added",
    "study_synthesis_ready",
    "study_collections_list",
    "study_collection_created",
    "study_document_file_result",
    "study_search_rag_result",
    # Study Video Intelligence Events
    "study_video_context_result",
    "study_explain_video_moment_result",
    "study_explain_video_visual_result",
    "study_search_video_transcript_result",
    "study_ask_video_result",
    "study_video_note_saved",
    "study_video_progress_updated",
    "study_video_url_ingested",
    "study_error",
    # Study Folder Sync & Courses
    "study_folder_linked",
    "study_folder_unlinked",
    "study_folder_synced",
    "study_ask_course_result",
    "study_course_details",
    "study_document_retried",
    "study_generation_cancelled",
    "study_document_ast_result",
    "study_academic_reasoning_result",
    "study_academic_reasoning_progress",
    "study_editorial_plan_result",
    "study_editorial_plan_progress",
    "study_generated_document_status_result",
    "study_generated_document_progress",
    "study_generated_document_result",
    "study_generated_document_file_result",
    # Phase 6 — Study Modes, Active Recall & Adaptive Learning
    "study_mode_progress_event",
    "study_mode_readiness_result",
    "study_mode_flashcards_result",
    "study_mode_flashcard_saved",
    "study_mode_flashcard_deleted",
    "study_mode_flashcard_reviewed",
    "study_mode_cornell_result",
    "study_mode_cornell_entry_saved",
    "study_mode_cornell_note_saved",
    "study_mode_cornell_exported",
    "study_mode_assessments_result",
    "study_mode_assessment_generated",
    "study_mode_question_checked",
    "study_mode_assessment_submitted",
    "study_mode_active_recall_result",
    "study_mode_active_recall_submitted",
    "study_mode_daily_queue_result",
    "study_mode_progress_result",
    "study_mode_session_updated",
    "study_mode_sessions_list",
    # Phase 7 — JARVIS Study Integration
    "study_operation_status",
    "study_navigate",
    # Phase 2 — Action Bus state events
    "action_status",
    "action_operations_list",
    "action_cancel_result",
    # Phase 6 — Multi-Module Orchestration & Computer Agent live events
    "orchestration_status",
    "computer_context_updated",
    "sentinel_status",
    "sentinel_audit_completed",
    "sentinel_event",
    "sentinel_baseline",
    "sentinel_known_good_updated",
    "sentinel_action_proposed",
    "sentinel_action_result",
    "sentinel_actions_list",
    # Human-in-the-Loop Permission Gateway Events
    "action_confirm_request",
    "permission_request_created",
    "permission_request_approved",
    "permission_request_denied",
    "permission_request_expired",
    "permission_capability_result",
    "permission_execution_result",
    "permission_pending_list",
    "mission_subdag_proposal_result",
    "mission_subdag_history",
    "mission_subdag_proposed",
    "mission_subdag_applied",
    "mission_subdag_rejected",
    "mission_plan_evaluation_result",
    "mission_adaptation_proposal_result",
    "mission_adaptation_history",
    "mission_checkpoint_created",
    "mission_checkpoint_restored",
    "mission_plan_status",
    "mission_federation_status_response",
    "mission_federation_scale_response",
    "mission_federation_rebalance_response",
    "subswarm_created",
    "subswarm_scaled",
    "subswarm_rebalanced",
    "subswarm_recovered",
    "cross_swarm_conflict",
    "federated_arbitration",
    "federation_rebalanced",
    "execution_mode_selected",
    "execution_mode_changed",
    "worker_started",
    "worker_reused",
    "worker_replaced",
    "ipc_backpressure",
    "adaptive_scaling",
    "worker_pool_scaled",
    "mission_federation_switch_mode_response",
    "ipc_transport_selected",
    "ipc_transport_changed",
    "ipc_send_latency",
    "ipc_receive_latency",
    "ipc_roundtrip_latency",
    "shared_memory_allocated",
    "shared_memory_released",
    "shared_memory_status",
    # Phase 19 Distributed Multi-Host Federation events
    "node_joined",
    "node_failed",
    "node_recovered",
    "node_draining",
    "package_assigned",
    "cross_node_dependency",
    "lease_fenced",
    "network_retry",
    "network_timeout",
    "partition_detected",
    "partition_reconciled",
    "distributed_checkpoint",
    # Phase 19.1 Streaming Transport & Large Payload Resilience events
    "stream_started",
    "stream_progress",
    "stream_backpressure",
    "stream_retransmission",
    "stream_completed",
    "stream_failed",
    "stream_resumed",
    # Phase 20 Multithreaded I/O Dispatch & Stream Parallelism events
    "io_backend_selected",
    "io_backend_changed",
    "io_worker_started",
    "io_worker_replaced",
    "stream_group_created",
    "stream_group_rebalanced",
    "control_plane_latency",
    # Phase 21 QUIC/HTTP3 Transport & High-Concurrency Streams events
    "transport_selected",
    "connection_opened",
    "connection_closed",
    "stream_opened",
    "stream_closed",
    "stream_reset",
    "flow_control_backpressure",
    "transport_migrated",
    "quic_path_migrated",
    # Phase 42 Experience Memory & Cross-Mission Learning
    "mission_experience_memory_status_result",
    "mission_experience_curate_result",
    # Phase 44 Semantic Graph & Task Translation
    "mission_semantic_graph_status_result",
    # Phase 45 Runtime Contract Discovery & Schema Inference
    "mission_contract_discovery_status_result",
    "mission_contract_proposal_review_result",
    # Phase 46 Contract Drift Detection & Continuous Governance
    "mission_contract_health_status_result",
    "mission_contract_drift_review_result",
    "mission_contract_rollback_result",
    # Phase 47 Polymorphic Schema Semantics & Contract Compatibility
    "mission_polymorphic_schema_status_result",
    "mission_polymorphic_variant_review_result",
    "mission_polymorphic_compatibility_check_result",
    # Phase 48 Contract-Aware Autonomous Change Management
    "mission_contract_change_prediction_result",
    "mission_contract_migration_plan_result",
    "mission_contract_change_gate_action_result",
    # Phase 67 Long-Horizon Missions
    "mission_long_horizon_status_result",
    "mission_long_horizon_create_result",
    "mission_long_horizon_step_result",
    "mission_long_horizon_run_result",
    "mission_long_horizon_checkpoint_create_result",
    "mission_long_horizon_recover_result",
    "mission_long_horizon_adapt_result",
    "mission_long_horizon_completion_evaluate_result",
    # Phase 68 Engineering Quality Governance
    "mission_quality_governance_status_result",
    "mission_quality_governance_snapshot_result",
    "mission_quality_governance_baseline_result",
    "mission_quality_governance_gate_result",
    "mission_quality_governance_debt_list_result",
    "mission_quality_governance_trend_result",
    "mission_quality_governance_hotspots_result",
    # Phase 69 Autonomous Quality Debt Remediation
    "mission_debt_remediation_status_result",
    "mission_debt_remediation_validate_result",
    "mission_debt_remediation_root_cause_result",
    "mission_debt_remediation_options_result",
    "mission_debt_remediation_plan_result",
    "mission_debt_remediation_execute_result",
    "mission_debt_remediation_resolve_result",
    # Phase 70 Autonomous Release Readiness & Production Governance
    "mission_release_readiness_status_result",
    "mission_release_readiness_baseline_result",
    "mission_release_readiness_evaluate_result",
    "mission_release_readiness_plan_result",
    "mission_release_readiness_gate_result",
    "mission_release_readiness_rollback_result",
    # Phase 71 Autonomous Production Operations & Incident Governance
    "mission_production_operations_status_result",
    "mission_production_operations_observe_result",
    "mission_production_operations_health_result",
    "mission_production_operations_slo_result",
    "mission_production_operations_remediate_result",
    "mission_production_operations_rollback_result",
    "mission_production_operations_replay_result",
    # Phase 72 Autonomous Reliability Intelligence & Preventive Operations
    "mission_reliability_status_result",
    "mission_reliability_observe_result",
    "mission_reliability_anomalies_result",
    "mission_reliability_predict_result",
    "mission_reliability_plan_result",
    "mission_reliability_execute_result",
    "mission_reliability_replay_result",
    # Critical runtime server events & transport errors (Increment 3 reconciliation)
    "architecture_snapshot",
    "coding_session_error",
    "error",
    "lecture_error",
    "mission_understanding",
    "mission_understanding_review_ack",
    "mission_timeline",
    "project_intake_status",
    "safety_refusal",
    "sentinel_review_result",
    "sentinel_shadow_telemetry",
    "study_document_deleted",
    # Active Mission Control / Intent / Collaboration / Swarm / Evolution / Multi-Agent responses
    "mission_control_state",
    "mission_control_command_result",
    "mission_control_events",
    "mission_intent_preview_result",
    "mission_intent_result",
    "mission_predict_impact_result",
    "mission_predictions_result",
    "mission_collaboration_status_response",
    "mission_collaboration_arbitrate_response",
    "mission_swarm_status_response",
    "mission_swarm_reassign_response",
    "mission_architecture_evolution_status_result",
    "mission_architecture_evolution_observe_result",
    "mission_architecture_evolution_evaluate_result",
    "mission_self_modification_status_result",
    "mission_self_modification_execute_result",
    "mission_self_modification_rollback_result",
    "mission_multi_agent_coordination_status_result",
    "mission_multi_agent_intent_submit_result",
    "mission_multi_agent_arbitrate_result",
    "mission_multi_agent_schedule_result",
    # Impact prediction broadcasts
    "IMPACT_APPLIED",
    "IMPACT_OUTCOME_RECORDED",
    "IMPACT_PREDICTION_REJECTED",
    "IMPACT_PREDICTION_STARTED",
    "IMPACT_PREDICTION_COMPLETED",
    "IMPACT_PREDICTION_STALE",
    "IMPACT_REVIEW_REQUIRED",
    # Phase 42-50 Governance / Loop / Decision / Build / Behavioral Proof Results
    "mission_loop_status_result",
    "mission_loop_step_result",
    "mission_loop_run_result",
    "mission_loop_respond_human_result",
    "mission_decision_quality_status_result",
    "mission_policy_proposal_review_result",
    "mission_policy_rollback_result",
    "mission_build_contract_extraction_status_result",
    "mission_dynamic_consumer_resolution_result",
    "mission_build_contract_trigger_extract_result",
    "mission_behavioral_baseline_status_result",
    "mission_behavioral_proof_status_result",
    "mission_behavioral_proof_trigger_result",
    # Mission engineering engines (completion, state, graphs, verification, synthesis)
    "mission_continuous_verification_run_result",
    "mission_continuous_verification_status_result",
    "mission_cross_project_learning_status_result",
    "mission_cross_project_learning_transfer_result",
    "mission_massive_project_state_plan_change_result",
    "mission_massive_project_state_status_result",
    "mission_scc_graph_query_impact_result",
    "mission_scc_graph_status_result",
    "mission_symbol_graph_query_impact_result",
    "mission_symbol_graph_status_result",
    "mission_task_completion_run_result",
    "mission_task_completion_status_result",
    "mission_test_synthesis_generate_result",
    "mission_test_synthesis_status_result",
    # Phase 3A — Obsidian Intelligence (RAG & Vault Config)
    "obsidian_vault_status",
    "obsidian_rag_status_result",
    "obsidian_rag_search_result",
    # Study Document / Flashcard incremental updates
    "study_document_uploaded",
    "study_flashcard_updated",
    # Phase 3B — Web Intelligence
    "web_research_status",
    "web_search_result",
    "web_fetch_page_result",
}


CLIENT_MESSAGE_TYPES = {
    "directive",
    "select_template",
    "toggle_voice",
    "voice_set_mode",
    "voice_set_language",
    "voice_cancel",
    "voice_speak",
    "voice_stop_speaking",
    "voice_resume_listening",
    "voice_get_status",
    "run_project",
    "stop_project",
    "get_notes",
    "read_note",
    "save_note",
    "get_vault_diagnostics",
    "audit_note_quality",
    "enrich_note",
    "rollback_note",
    "get_queue_status",
    "pause_queue_worker",
    "resume_queue_worker",
    "start_improvement_batch",
    "delete_rule",
    "delete_architecture",
    "delete_decision",
    "get_rules",
    "get_planner_state",
    "get_ast_state",
    "list_projects",
    "create_project",
    "delete_project",
    "open_project",
    "save_project_file",
    "create_project_file",
    "rename_project_file",
    "delete_project_file",
    "index_project",
    "find_references",
    "semantic_search",
    "create_coding_session",
    "apply_coding_session",
    "rollback_coding_session",
    "get_coding_session",
    "mission_list",
    "mission_create",
    "mission_delete",
    "mission_get",
    "mission_update",
    "mission_set_status",
    "work_package_create",
    "work_package_update",
    "work_package_set_status",
    "work_package_add_dependency",
    "deliverable_create",
    "deliverable_update",
    "deliverable_set_status",
    "evidence_attach",
    "criterion_create",
    "criterion_set_status",
    "mission_resume_snapshot",
    "mission_execute_work_package",
    "mission_apply_execution",
    "mission_review_execution",
    "mission_retry_execution",
    "mission_cancel_execution",
    "mission_release_stale_lock",
    "mission_autonomy_run",
    "mission_plan_decompose",
    "mission_checkpoint_create",
    "mission_checkpoint_restore",
    "mission_subdag_propose",
    "mission_subdag_get_history",
    "mission_plan_evaluate",
    "mission_adaptation_propose",
    "mission_adaptation_get_history",
    "mission_swarm_status",
    "mission_swarm_reassign",
    "mission_collaboration_status",
    "mission_collaboration_arbitrate",
    "mission_federation_status",
    "mission_federation_scale",
    "mission_federation_rebalance",
    "mission_federation_switch_mode",
    "mission_understanding_get",
    "mission_understanding_review",
    "mission_timeline_get",
    "start_lecture_recording",
    "stop_lecture_recording",
    "get_lecture_status",
    "list_lecture_history",
    "generate_lecture_lesson",
    "submit_lecture_quiz",
    # Study Experience
    "study_list_documents",
    "study_get_document",
    "study_upload_document",
    "study_delete_document",
    "study_update_progress",
    "study_contextual_assist",
    "study_ask_paper",
    "study_generate_summary",
    "study_generate_cornell",
    "study_save_to_knowledge",
    "study_save_to_vault",
    "study_generate_quiz",
    "study_submit_quiz",
    "study_list_flashcards",
    "study_review_flashcard",
    "study_add_reading_note",
    "study_add_highlight",
    "study_synthesize_documents",
    "study_list_collections",
    "study_create_collection",
    "study_get_document_file",
    "study_search_rag",
    # Study Video Intelligence
    "study_get_video_context",
    "study_explain_video_moment",
    "study_explain_video_visual",
    "study_search_video_transcript",
    "study_ask_video",
    "study_save_video_note",
    "study_update_video_progress",
    "study_ingest_video_url",
    # Study Folder Sync & Courses
    "study_link_folder",
    "study_unlink_folder",
    "study_sync_folder",
    "study_ask_course",
    "study_get_course_details",
    "study_retry_document",
    "study_cancel_generation",
    "study_get_document_ast",
    "study_get_academic_reasoning",
    "study_generate_academic_reasoning",
    "study_get_editorial_plan",
    "study_generate_editorial_plan",
    "study_get_generated_document_status",
    "study_generate_study_document",
    "study_get_generated_document_file",
    # Phase 6 — Study Modes, Active Recall & Adaptive Learning
    "study_mode_get_readiness",
    "study_mode_get_flashcards",
    "study_mode_generate_flashcards",
    "study_mode_edit_flashcard",
    "study_mode_delete_flashcard",
    "study_mode_create_flashcard",
    "study_mode_regenerate_flashcard",
    "study_mode_review_flashcard",
    "study_mode_get_cornell",
    "study_mode_generate_cornell",
    "study_mode_edit_cornell_entry",
    "study_mode_add_cornell_note",
    "study_mode_export_cornell_vault",
    "study_mode_get_assessments",
    "study_mode_generate_assessment",
    "study_mode_check_question",
    "study_mode_submit_assessment",
    "study_mode_get_active_recall",
    "study_mode_generate_active_recall",
    "study_mode_submit_active_recall",
    "study_mode_get_daily_queue",
    "study_mode_get_progress",
    "study_mode_start_session",
    "study_mode_update_session",
    "study_mode_pause_session",
    "study_mode_resume_session",
    "study_mode_complete_session",
    "study_mode_list_sessions",
    # Phase 7 — JARVIS Study Integration
    "study_cancel_operation",
    "study_get_operation_status",
    "sentinel_get_status",
    "sentinel_run_audit",
    "sentinel_get_baseline",
    "sentinel_accept_known_good",
    "sentinel_get_actions",
    "sentinel_approve_action",
    "sentinel_reject_action",
    "sentinel_rollback_action",
    "sentinel_submit_review",
    "sentinel_get_shadow_telemetry",
    "mission_control_get",
    "mission_control_event_stream",
    "mission_control_command",
    "mission_intent_preview",
    "mission_intent_change",
    "mission_predict_impact",
    "mission_get_predictions",
    "mission_loop_status",
    "mission_loop_step",
    "mission_loop_run",
    "mission_loop_respond_human",
    "mission_decision_quality_status",
    "mission_policy_proposal_review",
    "mission_policy_rollback",
    # Phase 42
    "mission_experience_memory_status",
    "mission_experience_curate",
    # Phase 44
    "mission_semantic_graph_status",
    # Phase 45
    "mission_contract_discovery_status",
    "mission_contract_proposal_review",
    # Phase 46
    "mission_contract_health_status",
    "mission_contract_drift_review",
    "mission_contract_rollback",
    # Phase 47
    "mission_polymorphic_schema_status",
    "mission_polymorphic_variant_review",
    "mission_polymorphic_compatibility_check",
    # Phase 48
    "mission_contract_change_prediction",
    "mission_contract_migration_plan",
    "mission_contract_change_gate_action",
    # Phase 49
    "mission_build_contract_extraction_status",
    "mission_dynamic_consumer_resolution",
    "mission_build_contract_trigger_extract",
    # Phase 50
    "mission_behavioral_baseline_status",
    "mission_behavioral_proof_status",
    "mission_behavioral_proof_trigger",
    # Phase 64
    "mission_architecture_evolution_status",
    "mission_architecture_evolution_observe",
    "mission_architecture_evolution_evaluate",
    # Phase 65
    "mission_self_modification_status",
    "mission_self_modification_execute",
    "mission_self_modification_rollback",
    # Phase 66
    "mission_multi_agent_coordination_status",
    "mission_multi_agent_intent_submit",
    "mission_multi_agent_arbitrate",
    "mission_multi_agent_schedule",
    # Phase 67
    "mission_long_horizon_status",
    "mission_long_horizon_create",
    "mission_long_horizon_step",
    "mission_long_horizon_run",
    "mission_long_horizon_checkpoint_create",
    "mission_long_horizon_recover",
    "mission_long_horizon_adapt",
    "mission_long_horizon_completion_evaluate",
    # Phase 68
    "mission_quality_governance_status",
    "mission_quality_governance_snapshot",
    "mission_quality_governance_baseline",
    "mission_quality_governance_gate",
    "mission_quality_governance_debt_list",
    "mission_quality_governance_trend",
    "mission_quality_governance_hotspots",
    # Phase 69
    "mission_debt_remediation_status",
    "mission_debt_remediation_validate",
    "mission_debt_remediation_root_cause",
    "mission_debt_remediation_options",
    "mission_debt_remediation_plan",
    "mission_debt_remediation_execute",
    "mission_debt_remediation_resolve",
    # Phase 70
    "mission_release_readiness_status",
    "mission_release_readiness_baseline",
    "mission_release_readiness_evaluate",
    "mission_release_readiness_plan",
    "mission_release_readiness_gate",
    "mission_release_readiness_rollback",
    # Phase 71
    "mission_production_operations_status",
    "mission_production_operations_observe",
    "mission_production_operations_health",
    "mission_production_operations_slo",
    "mission_production_operations_remediate",
    "mission_production_operations_rollback",
    "mission_production_operations_replay",
    # Phase 72
    "mission_reliability_status",
    "mission_reliability_observe",
    "mission_reliability_anomalies",
    "mission_reliability_predict",
    "mission_reliability_plan",
    "mission_reliability_execute",
    "mission_reliability_replay",
    # Human-in-the-Loop Permission Gateway Operations
    "action_confirm_response",
    "permission_get_pending",
    "permission_approve",
    "permission_deny",
    "permission_rollback",
    "permission_resolve_choice",
    # Continuous Verification, Graph Impact, Cross-Project Learning, and Test Synthesis
    "mission_continuous_verification_run",
    "mission_continuous_verification_status",
    "mission_cross_project_learning_status",
    "mission_cross_project_learning_transfer",
    "mission_massive_project_state_plan_change",
    "mission_massive_project_state_status",
    "mission_scc_graph_query_impact",
    "mission_scc_graph_status",
    "mission_symbol_graph_query_impact",
    "mission_symbol_graph_status",
    "mission_task_completion_run",
    "mission_task_completion_status",
    "mission_test_synthesis_generate",
    "mission_test_synthesis_status",
    # Phase 3A — Obsidian Intelligence (RAG & Vault Config)
    "obsidian_get_vault_status",
    "obsidian_remove_vault",
    "obsidian_rag_status",
    "obsidian_rag_reindex",
    "obsidian_rag_cancel",
    "obsidian_rag_search",
    # Phase 3B — Web Intelligence
    "web_search_query",
    "web_fetch_page",
    "web_research_cancel",
    # Phase 5 & Phase 6 — Action Bus, Orchestration & Computer Agent
    "action_get_operations",
    "action_cancel",
    "computer_perceive",
    "orchestration_plan",
    "orchestration_query",
    "orchestration_execute",
    "orchestration_cancel",
}

MISSION_CLIENT_REQUIRED_FIELDS = {
    "mission_continuous_verification_run": (),
    "mission_continuous_verification_status": (),
    "mission_cross_project_learning_status": (),
    "mission_cross_project_learning_transfer": (),
    "mission_massive_project_state_plan_change": (),
    "mission_massive_project_state_status": (),
    "mission_scc_graph_query_impact": (),
    "mission_scc_graph_status": (),
    "mission_symbol_graph_query_impact": (),
    "mission_symbol_graph_status": (),
    "mission_task_completion_run": (),
    "mission_task_completion_status": (),
    "mission_test_synthesis_generate": (),
    "mission_test_synthesis_status": (),
    "action_confirm_response": ("request_id", "decision"),
    "permission_get_pending": (),
    "permission_approve": ("request_id",),
    "permission_deny": ("request_id",),
    "permission_rollback": ("request_id",),
    "permission_resolve_choice": ("request_id", "action"),
    "mission_long_horizon_status": (),
    "mission_long_horizon_create": (),
    "mission_long_horizon_step": (),
    "mission_long_horizon_run": (),
    "mission_long_horizon_checkpoint_create": (),
    "mission_long_horizon_recover": (),
    "mission_long_horizon_adapt": (),
    "mission_long_horizon_completion_evaluate": (),
    # Phase 68
    "mission_quality_governance_status": (),
    "mission_quality_governance_snapshot": (),
    "mission_quality_governance_baseline": (),
    "mission_quality_governance_gate": (),
    "mission_quality_governance_debt_list": (),
    "mission_quality_governance_trend": (),
    "mission_quality_governance_hotspots": (),
    # Phase 69
    "mission_debt_remediation_status": (),
    "mission_debt_remediation_validate": (),
    "mission_debt_remediation_root_cause": (),
    "mission_debt_remediation_options": (),
    "mission_debt_remediation_plan": (),
    "mission_debt_remediation_execute": (),
    "mission_debt_remediation_resolve": (),
    # Phase 70
    "mission_release_readiness_status": (),
    "mission_release_readiness_baseline": (),
    "mission_release_readiness_evaluate": (),
    "mission_release_readiness_plan": (),
    "mission_release_readiness_gate": (),
    "mission_release_readiness_rollback": (),
    # Phase 71
    "mission_production_operations_status": (),
    "mission_production_operations_observe": (),
    "mission_production_operations_health": (),
    "mission_production_operations_slo": (),
    "mission_production_operations_remediate": (),
    "mission_production_operations_rollback": (),
    "mission_production_operations_replay": (),
    # Phase 72
    "mission_reliability_status": (),
    "mission_reliability_observe": (),
    "mission_reliability_anomalies": (),
    "mission_reliability_predict": (),
    "mission_reliability_plan": (),
    "mission_reliability_execute": (),
    "mission_reliability_replay": (),
    "mission_multi_agent_coordination_status": (),
    "mission_multi_agent_intent_submit": (),
    "mission_multi_agent_arbitrate": (),
    "mission_multi_agent_schedule": (),
    "mission_architecture_evolution_status": (),
    "mission_architecture_evolution_observe": (),
    "mission_architecture_evolution_evaluate": (),
    "mission_self_modification_status": (),
    "mission_self_modification_execute": (),
    "mission_self_modification_rollback": (),
    "mission_behavioral_baseline_status": (),
    "mission_behavioral_proof_status": (),
    "mission_behavioral_proof_trigger": (),
    "mission_build_contract_extraction_status": (),
    "mission_dynamic_consumer_resolution": (),
    "mission_build_contract_trigger_extract": (),
    "mission_contract_change_prediction": (),
    "mission_contract_migration_plan": ("migration_id",),
    "mission_contract_change_gate_action": ("action",),
    "mission_decision_quality_status": ("mission_id",),
    "mission_policy_proposal_review": ("proposal_id", "action"),
    "mission_policy_rollback": (),
    "mission_experience_memory_status": (),
    "mission_experience_curate": ("experience_id", "action"),
    "mission_semantic_graph_status": (),
    "mission_contract_discovery_status": (),
    "mission_contract_proposal_review": ("proposal_id", "action"),
    "mission_contract_health_status": (),
    "mission_contract_drift_review": ("drift_id", "action"),
    "mission_contract_rollback": ("contract_id", "target_version"),
    "mission_polymorphic_schema_status": (),
    "mission_polymorphic_variant_review": ("schema_id", "variant_id", "action"),
    "mission_polymorphic_compatibility_check": ("schema_id",),
    "mission_loop_status": ("mission_id",),
    "mission_loop_step": ("mission_id",),
    "mission_loop_run": ("mission_id",),
    "mission_loop_respond_human": ("mission_id", "action"),
    "mission_control_command": ("command_id", "mission_id", "command_type"),
    "mission_intent_preview": ("mission_id",),
    "mission_intent_change": ("mission_id",),
    "mission_predict_impact": ("mission_id",),
    "mission_get_predictions": ("mission_id",),
    "mission_list": ("project_id",),
    "mission_create": ("project_id", "title", "objective"),
    "mission_get": ("project_id", "mission_id"),
    "mission_update": ("project_id", "mission_id", "expected_version", "changes"),
    "mission_set_status": ("project_id", "mission_id", "expected_version", "status"),
    "work_package_create": ("project_id", "mission_id", "title"),
    "work_package_update": ("project_id", "mission_id", "work_package_id", "expected_version", "changes"),
    "work_package_set_status": ("project_id", "mission_id", "work_package_id", "expected_version", "status"),
    "work_package_add_dependency": (
        "project_id", "mission_id", "work_package_id", "dependency_id", "expected_version",
    ),
    "deliverable_create": ("project_id", "mission_id", "work_package_id", "name"),
    "deliverable_update": ("project_id", "mission_id", "deliverable_id", "expected_version", "changes"),
    "deliverable_set_status": ("project_id", "mission_id", "deliverable_id", "expected_version", "status"),
    "evidence_attach": ("project_id", "mission_id", "work_package_id", "kind", "source_ref"),
    "criterion_create": ("project_id", "mission_id", "owner_type", "owner_id", "description"),
    "criterion_set_status": ("project_id", "mission_id", "criterion_id", "expected_version", "status"),
    "mission_resume_snapshot": ("project_id", "mission_id"),
    "mission_execute_work_package": (
        "project_id", "mission_id", "work_package_id",
        "expected_mission_version", "expected_work_package_version",
    ),
    "mission_apply_execution": (
        "project_id", "mission_id", "execution_id", "expected_execution_version", "confirmed",
    ),
    "mission_review_execution": (
        "project_id", "mission_id", "execution_id", "decision", "review_note",
        "accepted_evidence_refs", "expected_execution_version",
    ),
    "mission_retry_execution": (
        "project_id", "mission_id", "execution_id", "expected_execution_version",
    ),
    "mission_cancel_execution": (
        "project_id", "mission_id", "execution_id", "expected_execution_version", "confirmed",
    ),
    "mission_release_stale_lock": (
        "project_id", "mission_id", "execution_id", "expected_execution_version", "confirmed",
    ),
    "mission_autonomy_run": (
        "project_id", "mission_id", "expected_mission_version", "confirmed",
    ),
    "mission_plan_decompose": (
        "project_id", "title", "objective",
    ),
    "mission_checkpoint_create": (
        "project_id", "mission_id",
    ),
    "mission_checkpoint_restore": (
        "project_id", "mission_id", "checkpoint_id",
    ),
    "mission_subdag_propose": (
        "project_id", "mission_id", "parent_task_id", "reason", "trigger",
    ),
    "mission_subdag_get_history": (
        "project_id", "mission_id",
    ),
    "mission_plan_evaluate": (
        "project_id", "mission_id",
    ),
    "mission_adaptation_propose": (
        "project_id", "mission_id", "proposal",
    ),
    "mission_adaptation_get_history": (
        "project_id", "mission_id",
    ),
    "mission_swarm_status": (
        "project_id", "mission_id",
    ),
    "mission_swarm_reassign": (
        "project_id", "mission_id", "task_id",
    ),
    "mission_collaboration_status": (
        "project_id", "mission_id",
    ),
    "mission_collaboration_arbitrate": (
        "project_id", "mission_id", "collaboration_id",
    ),
}


class WebSocketPayloadError(ValueError):
    pass


def validate_client_message(message: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(message, Mapping):
        raise WebSocketPayloadError("A mensagem WebSocket deve ser um objeto JSON.")
    payload = dict(message)
    message_type = _as_str(payload.get("type")).strip()
    if message_type not in CLIENT_MESSAGE_TYPES:
        raise WebSocketPayloadError(f"Operacao WebSocket desconhecida: {message_type or 'sem type'}.")
    required_fields = MISSION_CLIENT_REQUIRED_FIELDS.get(message_type, ())
    missing = [field for field in required_fields if field not in payload or payload[field] is None or payload[field] == ""]
    if missing:
        raise WebSocketPayloadError(f"Payload {message_type} incompleto; faltam: {', '.join(missing)}.")
    for version_field in (
        "expected_version",
        "expected_mission_version",
        "expected_work_package_version",
        "expected_execution_version",
    ):
        if version_field not in required_fields:
            continue
        version = payload.get(version_field)
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise WebSocketPayloadError(f"{version_field} deve ser um inteiro positivo.")
    if message_type.endswith("_update") and not isinstance(payload.get("changes"), dict):
        raise WebSocketPayloadError("changes deve ser um objeto JSON.")
    if message_type == "save_project_file":
        if not _as_str(payload.get("project_id")).strip() or not _as_str(payload.get("filename")).strip():
            raise WebSocketPayloadError("save_project_file exige project_id e filename.")
        if not isinstance(payload.get("content"), str):
            raise WebSocketPayloadError("content deve ser texto.")
        expected_sha256 = _as_str(payload.get("expected_sha256")).strip().lower()
        if not re.fullmatch(r"[a-f0-9]{64}", expected_sha256):
            raise WebSocketPayloadError("expected_sha256 deve ser um SHA-256 valido.")
    if message_type == "create_project_file":
        if not _as_str(payload.get("project_id")).strip() or not _as_str(payload.get("filename")).strip():
            raise WebSocketPayloadError("create_project_file exige project_id e filename.")
    if message_type == "rename_project_file":
        if (
            not _as_str(payload.get("project_id")).strip()
            or not _as_str(payload.get("old_filename")).strip()
            or not _as_str(payload.get("new_filename")).strip()
        ):
            raise WebSocketPayloadError("rename_project_file exige project_id, old_filename e new_filename.")
    if message_type in {
        "mission_apply_execution",
        "mission_cancel_execution",
        "mission_release_stale_lock",
        "mission_autonomy_run",
    }:
        if payload.get("confirmed") is not True:
            raise WebSocketPayloadError(f"{message_type} exige confirmed=true.")
    if message_type == "mission_autonomy_run":
        max_work_packages = payload.get("max_work_packages", 1)
        if (
            isinstance(max_work_packages, bool)
            or not isinstance(max_work_packages, int)
            or max_work_packages < 1
            or max_work_packages > 3
        ):
            raise WebSocketPayloadError(
                "max_work_packages deve ser um inteiro entre 1 e 3."
            )
        if "test_mode" in payload and not isinstance(
            payload.get("test_mode"),
            bool,
        ):
            raise WebSocketPayloadError("test_mode deve ser booleano.")
    if message_type == "mission_review_execution":
        decision = _as_str(payload.get("decision")).strip().upper()
        if decision not in {"ACCEPT", "REJECT"}:
            raise WebSocketPayloadError("decision deve ser ACCEPT ou REJECT.")
        if not isinstance(payload.get("accepted_evidence_refs"), list):
            raise WebSocketPayloadError("accepted_evidence_refs deve ser uma lista.")
    return payload

_logged_unknown_types: set[str] = set()


def _as_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _as_bool(value: Any) -> bool:
    return bool(value)


def _log_unknown_message_type(message_type: str) -> None:
    if message_type not in _logged_unknown_types:
        print(f"[WebSocketSchema] Unknown outbound message type: {message_type}")
        _logged_unknown_types.add(message_type)


def normalize_canonical_sender(sender: Any) -> str:
    raw = _as_str(sender, "SISTEMA").strip()
    if not raw:
        return "SISTEMA"
    upper = raw.upper()
    if upper in {"OPENCLAW", "OPEN_CLAW", "JARVIS", "ASSISTANT", "AI", "ORCHESTRATOR", "ORQUESTRADOR"}:
        return "JARVIS"
    if upper in {"CLIENTE", "USER", "UTILIZADOR", "CEO"}:
        return "CLIENTE"
    if upper in {"SISTEMA", "SYSTEM"}:
        return "SISTEMA"
    return raw


def normalize_ws_message(message: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _normalize_ws_payload(message)
    request_id = message.get("request_id") if isinstance(message, Mapping) else None
    if isinstance(request_id, str):
        cleaned_request_id = request_id.strip()
        if cleaned_request_id and not normalized.get("request_id"):
            normalized["request_id"] = cleaned_request_id
    return normalized


def _normalize_ws_payload(message: Mapping[str, Any]) -> dict[str, Any]:
    message_type = _as_str(message.get("type"), "unknown")
    if message_type not in SERVER_MESSAGE_TYPES:
        _log_unknown_message_type(message_type)
        return dict(message)

    if message_type == "system":
        return {"type": "system", "content": _as_str(message.get("content"))}

    if message_type == "chat":
        normalized: dict[str, Any] = {
            "type": "chat",
            "sender": normalize_canonical_sender(message.get("sender")),
            "role": _as_str(message.get("role"), "System"),
            "content": _as_str(message.get("content")),
        }
        if message.get("audio"):
            normalized["audio"] = _as_str(message.get("audio"))
        if isinstance(message.get("study_card"), dict):
            normalized["study_card"] = dict(message["study_card"])
        norm_rag = _normalize_rag_sources(message.get("rag_sources"))
        if norm_rag:
            normalized["rag_sources"] = norm_rag
        norm_web = _normalize_web_sources(message.get("web_sources"))
        if norm_web:
            normalized["web_sources"] = norm_web
        return normalized

    if message_type == "study_operation_status":
        op = message.get("operation")
        return {
            "type": "study_operation_status",
            "operation": dict(op) if isinstance(op, dict) else {},
        }

    if message_type == "action_status":
        normalized_act: dict[str, Any] = {
            "type": "action_status",
            "request_id": _as_str(message.get("request_id")),
            "action": _as_str(message.get("action")),
            "state": _as_str(message.get("state"), "UNKNOWN"),
        }
        for opt_k in ("target_role", "caller_role", "operation_id", "timestamp", "stage", "message", "source_role"):
            if message.get(opt_k) is not None:
                normalized_act[opt_k] = _as_str(message.get(opt_k))
        if isinstance(message.get("hop_count"), int):
            normalized_act["hop_count"] = message["hop_count"]
        if isinstance(message.get("error"), dict):
            normalized_act["error"] = dict(message["error"])
        if "result" in message and message.get("result") is not None:
            normalized_act["result"] = message["result"]
        return normalized_act

    if message_type == "orchestration_status":
        out_orch: dict[str, Any] = {
            "type": "orchestration_status",
            "run_id": _as_str(message.get("run_id")),
            "status": _as_str(message.get("status"), "PLANNED"),
        }
        if message.get("operation_id") is not None:
            out_orch["operation_id"] = _as_str(message.get("operation_id"))
        if isinstance(message.get("progress_percentage"), (int, float)):
            out_orch["progress_percentage"] = int(message["progress_percentage"])
        if isinstance(message.get("run"), dict):
            out_orch["run"] = dict(message["run"])
        if message.get("timestamp") is not None:
            out_orch["timestamp"] = _as_str(message.get("timestamp"))
        return out_orch

    if message_type == "computer_context_updated":
        ctx_obj = message.get("context")
        out_ctx: dict[str, Any] = {
            "type": "computer_context_updated",
            "context": dict(ctx_obj) if isinstance(ctx_obj, dict) else {},
        }
        if message.get("timestamp") is not None:
            out_ctx["timestamp"] = _as_str(message.get("timestamp"))
        return out_ctx

    if message_type == "study_navigate":
        nav = message.get("navigation")
        return {
            "type": "study_navigate",
            "navigation": dict(nav) if isinstance(nav, dict) else {},
        }

    if message_type == "state":
        return {"type": "state", "value": _as_str(message.get("value"), "idle")}

    if message_type == "voice_status":
        normalized: dict[str, Any] = {
            "type": "voice_status",
            "status": _as_str(message.get("status"), "offline"),
        }
        for opt_str in (
            "text",
            "engine",
            "mode",
            "language",
            "detected_language",
            "model",
            "vad_backend",
            "capture_backend",
            "tts_backend",
            "device_name",
            "error_code",
            "error",
        ):
            if message.get(opt_str) is not None:
                normalized[opt_str] = _as_str(message.get(opt_str))
        for opt_bool in (
            "tts_available",
            "auto_send",
            "hands_free",
            "speaking",
            "interrupted",
            "session_resumable",
        ):
            if message.get(opt_bool) is not None:
                normalized[opt_bool] = bool(message.get(opt_bool))
        if isinstance(message.get("level"), (int, float)):
            normalized["level"] = float(message["level"])
        return normalized

    if message_type == "file":
        return {
            "type": "file",
            "filename": _as_str(message.get("filename")),
            "content": _as_str(message.get("content")),
        }

    if message_type == "kanban":
        return {
            "type": "kanban",
            "card_id": _as_str(message.get("card_id")),
            "status": _as_str(message.get("status"), "backlog"),
        }

    if message_type == "project_output":
        return {"type": "project_output", "content": _as_str(message.get("content"))}

    if message_type == "project_status":
        return {
            "type": "project_status",
            "running": _as_bool(message.get("running")),
            "preview_url": _as_str(message.get("preview_url")),
        }

    if message_type in {"rules_list", "rules_updated"}:
        return {"type": message_type, "rules": _as_list(message.get("rules"))}

    if message_type in {"architecture_list", "architecture_updated"}:
        return {"type": message_type, "architecture": _as_list(message.get("architecture"))}

    if message_type in {"decisions_list", "decisions_updated"}:
        return {"type": message_type, "decisions": _as_list(message.get("decisions"))}

    if message_type == "planner_state":
        data = message.get("data")
        return {"type": "planner_state", "data": data if isinstance(data, dict) or data is None else None}

    if message_type == "ast_state":
        data = message.get("data")
        return {"type": "ast_state", "data": data if isinstance(data, dict) or data is None else None}

    if message_type == "projects_list":
        return {"type": "projects_list", "projects": _as_list(message.get("projects"))}

    if message_type == "project_context":
        return {
            "type": "project_context",
            "context": message.get("context") if isinstance(message.get("context"), dict) else None,
            "files": message.get("files") if isinstance(message.get("files"), dict) else {},
            "file_hashes": message.get("file_hashes") if isinstance(message.get("file_hashes"), dict) else {},
            "symbols": message.get("symbols") if isinstance(message.get("symbols"), dict) else {},
        }

    if message_type == "project_file_save_result":
        return {
            "type": "project_file_save_result",
            "ok": _as_bool(message.get("ok")),
            "project_id": _as_str(message.get("project_id")),
            "filename": _as_str(message.get("filename")),
            "sha256": _as_str(message.get("sha256")),
            "size_bytes": message.get("size_bytes", 0),
            "error": _as_str(message.get("error")),
        }

    if message_type == "project_references":
        return {
            "type": "project_references",
            "data": message.get("data") if isinstance(message.get("data"), dict) else {},
        }

    if message_type == "semantic_results":
        return {"type": "semantic_results", "query": _as_str(message.get("query")), "content": _as_str(message.get("content"))}

    if message_type == "coding_session":
        return {
            "type": "coding_session",
            "data": message.get("data") if isinstance(message.get("data"), dict) or message.get("data") is None else None,
        }

    if message_type == "mission_list":
        return {"type": "mission_list", "project_id": _as_str(message.get("project_id")), "missions": _as_list(message.get("missions"))}

    if message_type == "mission_snapshot":
        return {
            "type": "mission_snapshot",
            "data": message.get("data") if isinstance(message.get("data"), dict) or message.get("data") is None else None,
        }

    if message_type in {"ui", "ui_action"}:
        return {"type": message_type, "action": _as_str(message.get("action"))}

    if message_type == "ui_theme":
        return {"type": "ui_theme", "theme": _as_str(message.get("theme"))}

    if message_type == "template_changed":
        return {
            "type": "template_changed",
            "template_name": _as_str(message.get("template_name")),
            "name": _as_str(message.get("name")),
            "description": _as_str(message.get("description")),
            "agents": _as_list(message.get("agents")),
            "tasks": _as_list(message.get("tasks")),
            "suggestions": _as_list(message.get("suggestions")),
        }

    if message_type == "arena_update":
        return {
            "type": "arena_update",
            "model_id": _as_str(message.get("model_id")),
            "status": _as_str(message.get("status")),
            "content": _as_str(message.get("content")),
            "time": message.get("time", "-"),
            "tokens": message.get("tokens", "-"),
        }

    if message_type == "complete":
        return {"type": "complete", "result": _as_str(message.get("result"), "Sucesso")}

    if message_type == "notes_list":
        return {"type": "notes_list", "notes": _as_list(message.get("notes"))}

    if message_type == "note_content":
        return {
            "type": "note_content",
            "filename": _as_str(message.get("filename")),
            "content": _as_str(message.get("content")),
        }

    if message_type == "note_saved":
        return {
            "type": "note_saved",
            "filename": _as_str(message.get("filename")),
            "result": _as_str(message.get("result")),
        }

    if message_type == "lecture_lesson_generated":
        return {
            "type": "lecture_lesson_generated",
            "lesson": message.get("lesson") if isinstance(message.get("lesson"), dict) else {},
        }

    if message_type == "lecture_quiz_evaluated":
        return {
            "type": "lecture_quiz_evaluated",
            "topic": _as_str(message.get("topic")),
            "score": message.get("score", 100.0),
            "total_questions": message.get("total_questions", 3),
            "correct_answers": message.get("correct_answers", 3),
            "feedback": _as_str(message.get("feedback")),
            "transfer_passed": _as_bool(message.get("transfer_passed", True)),
            "transfer_feedback": _as_str(message.get("transfer_feedback")),
            "student_mastery": message.get("student_mastery", 0.95),
            "next_review_days": message.get("next_review_days", 3),
            "next_review_timestamp": message.get("next_review_timestamp", 0),
        }

    if message_type == "lecture_history_response":
        return {
            "type": "lecture_history_response",
            "history": _as_list(message.get("history")),
        }

    if message_type == "lecture_status_response":
        return {
            "type": "lecture_status_response",
            "is_recording": _as_bool(message.get("is_recording")),
            "session": message.get("session") if isinstance(message.get("session"), dict) else None,
        }

    return dict(message)


def system_message(content: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "system", "content": content})


def _normalize_rag_sources(raw_sources: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_sources, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_sources[:8]:
        if not isinstance(item, dict):
            continue
        rel_path = _as_str(item.get("rel_path"))
        if not rel_path:
            continue
        out.append(
            {
                "note_title": _as_str(item.get("note_title"), rel_path),
                "rel_path": rel_path,
                "section_heading": _as_str(item.get("section_heading")),
                "excerpt": _as_str(item.get("excerpt")),
                "score": float(item.get("score") or 0.0),
                "match_kind": _as_str(item.get("match_kind"), "hybrid"),
                "source_origin": _as_str(item.get("source_origin"), "vault_associado"),
                "tags": [str(t) for t in (item.get("tags") or [])[:6] if isinstance(t, (str, int, float))],
                "line_start": int(item.get("line_start") or 1),
                "line_end": int(item.get("line_end") or 1),
            }
        )
    return out


def _normalize_web_sources(raw_sources: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_sources, list):
        return []
    out: list[dict[str, Any]] = []
    for item in raw_sources[:10]:
        if not isinstance(item, dict):
            continue
        url = _as_str(item.get("url"))
        if not url:
            continue
        out.append(
            {
                "title": _as_str(item.get("title"), url),
                "url": url,
                "domain": _as_str(item.get("domain")),
                "excerpt": _as_str(item.get("excerpt")),
                "published_at": _as_str(item.get("published_at")) or None,
                "provider": _as_str(item.get("provider"), "web"),
                "fetched": bool(item.get("fetched", False)),
            }
        )
    return out


def chat_message(
    sender: Any,
    role: Any,
    content: Any,
    audio: Any = None,
    study_card: Any = None,
    rag_sources: Any = None,
    web_sources: Any = None,
) -> dict[str, Any]:
    message: dict[str, Any] = {"type": "chat", "sender": sender, "role": role, "content": content}
    if audio:
        message["audio"] = audio
    if isinstance(study_card, dict):
        message["study_card"] = dict(study_card)
    norm_sources = _normalize_rag_sources(rag_sources)
    if norm_sources:
        message["rag_sources"] = norm_sources
    norm_web = _normalize_web_sources(web_sources)
    if norm_web:
        message["web_sources"] = norm_web
    return normalize_ws_message(message)


def state_message(value: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "state", "value": value})


def file_message(filename: Any, content: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "file", "filename": filename, "content": content})


def kanban_message(card_id: Any, status: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "kanban", "card_id": card_id, "status": status})


def project_output_message(content: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "project_output", "content": content})


def rules_message(rules: Any, updated: bool = False) -> dict[str, Any]:
    return normalize_ws_message({"type": "rules_updated" if updated else "rules_list", "rules": rules})


def planner_state_message(data: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "planner_state", "data": data})


def ui_message(action: Any, kind: str = "ui") -> dict[str, Any]:
    return normalize_ws_message({"type": kind, "action": action})


def ui_theme_message(theme: Any) -> dict[str, Any]:
    return normalize_ws_message({"type": "ui_theme", "theme": theme})
