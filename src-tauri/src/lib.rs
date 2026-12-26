pub mod commands;
pub mod error;
pub mod knowledge;
pub mod logging;
pub mod mcp;
pub mod permissions;
pub mod process;
pub mod protocol;
pub mod sentinel;
pub mod storage;
pub mod workers;
pub mod workflows;

use std::collections::HashMap;
use std::sync::Arc;
use tauri::{Emitter, Manager};
use tokio::sync::Mutex;

pub const SHELL_NAME: &str = "tauri";
pub const APP_DISPLAY_NAME: &str = "JARVIS OS";
pub const JARVIS_GLOBAL_SHORTCUT_EVENT: &str = "jarvis:global_shortcut";
pub const JARVIS_TRAY_ACTION_EVENT: &str = "jarvis:tray_action";

#[cfg(desktop)]
pub fn refresh_tray_tooltip(
    app: &tauri::AppHandle,
    active_agents: usize,
    unread_briefings: usize,
    paused: bool,
) {
    if let Some(tray) = app.tray_by_id("jarvis-tray") {
        let tooltip = if paused {
            format!(
                "{APP_DISPLAY_NAME} — Agentes proativos em pausa · {unread_briefings} briefings por ler"
            )
        } else if unread_briefings > 0 {
            format!(
                "{APP_DISPLAY_NAME} — {active_agents} agentes ativos · {unread_briefings} briefings por ler"
            )
        } else {
            format!("{APP_DISPLAY_NAME} — {active_agents} agentes proativos ativos")
        };
        let _ = tray.set_tooltip(Some(&tooltip));
    }
}

#[cfg(not(desktop))]
pub fn refresh_tray_tooltip(
    _app: &tauri::AppHandle,
    _active_agents: usize,
    _unread_briefings: usize,
    _paused: bool,
) {
}

fn focus_main_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.unminimize();
        let _ = window.show();
        let _ = window.set_focus();
    }
}

#[cfg(desktop)]
fn setup_desktop_tray_and_shortcuts(app: &mut tauri::App) {
    use tauri::menu::{Menu, MenuItem};
    use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
    use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

    if let (
        Ok(open_item),
        Ok(quick_hub_item),
        Ok(proactive_item),
        Ok(toggle_pause_item),
        Ok(quit_item),
    ) = (
        MenuItem::with_id(app, "tray_open", "Abrir JARVIS OS", true, None::<&str>),
        MenuItem::with_id(
            app,
            "tray_quick_palette",
            "Paleta Rápida & Briefings (Alt+Space)",
            true,
            None::<&str>,
        ),
        MenuItem::with_id(
            app,
            "tray_open_proactive",
            "Agentes Proativos",
            true,
            None::<&str>,
        ),
        MenuItem::with_id(
            app,
            "tray_toggle_pause",
            "Pausar / Retomar Agentes Proativos",
            true,
            None::<&str>,
        ),
        MenuItem::with_id(app, "tray_quit", "Sair", true, None::<&str>),
    ) {
        if let Ok(menu) = Menu::with_items(
            app,
            &[
                &open_item,
                &quick_hub_item,
                &proactive_item,
                &toggle_pause_item,
                &quit_item,
            ],
        ) {
            let mut tray_builder = TrayIconBuilder::with_id("jarvis-tray")
                .menu(&menu)
                .tooltip(APP_DISPLAY_NAME)
                .show_menu_on_left_click(false)
                .on_menu_event(|app_handle, event| match event.id.as_ref() {
                    "tray_open" => focus_main_window(app_handle),
                    "tray_quick_palette" => {
                        focus_main_window(app_handle);
                        let _ = app_handle.emit(
                            JARVIS_GLOBAL_SHORTCUT_EVENT,
                            serde_json::json!({
                                "action": "quick_hub",
                                "shortcut": "Alt+Space",
                            }),
                        );
                    }
                    "tray_open_proactive" => {
                        focus_main_window(app_handle);
                        let _ = app_handle.emit(
                            JARVIS_TRAY_ACTION_EVENT,
                            serde_json::json!({
                                "action": "navigate",
                                "domain": "proactive",
                            }),
                        );
                    }
                    "tray_toggle_pause" => {
                        let handle = app_handle.clone();
                        tauri::async_runtime::spawn(async move {
                            if let Some(services) =
                                handle.try_state::<commands::media::RuntimeServices>()
                            {
                                if services.proactive.toggle_pause().await.is_ok() {
                                    if let Ok(payload) =
                                        services.proactive.get_state_payload(40).await
                                    {
                                        refresh_tray_tooltip(
                                            &handle,
                                            payload.active_agents_count,
                                            payload.unread_briefings_count,
                                            payload.paused,
                                        );
                                        let _ = handle.emit(
                                            commands::proactive::JARVIS_PROACTIVE_STATE_EVENT,
                                            &payload,
                                        );
                                    }
                                }
                            }
                        });
                    }
                    "tray_quit" => app_handle.exit(0),
                    _ => {}
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        focus_main_window(tray.app_handle());
                    }
                });
            if let Some(icon) = app.default_window_icon().cloned() {
                tray_builder = tray_builder.icon(icon);
            }
            if let Err(err) = tray_builder.build(app) {
                eprintln!("[jarvis-tauri] System tray init skipped: {err}");
            }
        }
    }

    let quick_invoke = Shortcut::new(Some(Modifiers::ALT), Code::Space);
    if let Err(err) = app.handle().plugin(
        tauri_plugin_global_shortcut::Builder::new()
            .with_handler(move |app_handle, shortcut, event| {
                if shortcut == &quick_invoke && event.state() == ShortcutState::Pressed {
                    focus_main_window(app_handle);
                    let _ = app_handle.emit(
                        JARVIS_GLOBAL_SHORTCUT_EVENT,
                        serde_json::json!({
                            "action": "quick_hub",
                            "shortcut": "Alt+Space",
                        }),
                    );
                }
            })
            .build(),
    ) {
        eprintln!("[jarvis-tauri] Global shortcut plugin init skipped: {err}");
    } else if let Err(err) = app.global_shortcut().register(quick_invoke) {
        eprintln!("[jarvis-tauri] Global shortcut Alt+Space unavailable (continuing): {err}");
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let headless_worker_verify = std::env::var_os("JARVIS_EXIT_AFTER_WORKER_VERIFY").is_some();
    let mut builder = tauri::Builder::default();
    #[cfg(desktop)]
    if !headless_worker_verify {
        builder = builder.plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            focus_main_window(app);
        }));
    }
    let app = builder
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_opener::init())
        .setup(move |app| {
            #[cfg(desktop)]
            if !headless_worker_verify {
                setup_desktop_tray_and_shortcuts(app);
            }
            let tauri_resource_dir = app.path().resource_dir().ok();
            let tauri_local_data_dir = app.path().app_local_data_dir().ok();
            let app_paths = permissions::path_jail::resolve_app_paths(
                tauri_resource_dir.as_deref(),
                tauri_local_data_dir.as_deref(),
            );
            let project_root = app_paths.data_root;
            let resource_root = app_paths.resource_root;
            let workspace_dir = project_root.join("workspace");
            let initial_preview_root = if workspace_dir.is_dir() {
                Some(workspace_dir)
            } else {
                None
            };

            let db = Arc::new(
                storage::sqlite::SqliteDatabase::open(project_root.join("database.db")).map_err(
                    |err| Box::new(std::io::Error::other(err)) as Box<dyn std::error::Error>,
                )?,
            );
            let study_store = Arc::new(
                storage::study_store::StudyStore::open(project_root.join("data").join("study"))
                    .map_err(|err| {
                        Box::new(std::io::Error::other(err)) as Box<dyn std::error::Error>
                    })?,
            );

            let worker_config =
                workers::supervisor::WorkerSupervisorConfig::for_workspace(project_root.clone())
                    .with_resource_root(resource_root.clone())
                    .with_canonical_db_path(db.database_path().to_path_buf());
            let worker_supervisor = Arc::new(workers::supervisor::WorkerSupervisor::new(worker_config));
            let permission_gateway = Arc::new(permissions::gateway::PermissionGateway::new(
                permissions::gateway::DEFAULT_PERMISSION_TTL,
            ));
            let worker_supervisor_for_pid = Arc::clone(&worker_supervisor);
            let sentinel_scheduler = Arc::new(
                sentinel::scheduler::SentinelScheduler::with_default_read_only(Arc::new(move || {
                    worker_supervisor_for_pid.live_pids()
                })),
            );

            let app_handle_for_perm = app.handle().clone();
            let app_handle_for_worker_ev = app.handle().clone();
            let app_handle_for_action_bus = app.handle().clone();
            let db_for_setup = Arc::clone(&db);
            let gateway_for_setup = Arc::clone(&permission_gateway);
            let workers_for_setup = Arc::clone(&worker_supervisor);
            let root_for_loopback = project_root.clone();
            let resource_for_loopback = resource_root.clone();
            let (action_bus_ref, loopback, preview) = tauri::async_runtime::block_on(async move {
                gateway_for_setup
                    .set_notifier(Arc::new(move |record| {
                        let _ = app_handle_for_perm.emit("permission.requested", record);
                        let _ = app_handle_for_perm.emit(
                            commands::dispatch::JARVIS_EVENT_NAME,
                            serde_json::json!({
                                "type": "permission_request_created",
                                "request": commands::security::permission_record_to_frontend_json(record),
                            }),
                        );
                    }))
                    .await;
                let action_bus_sink: workers::rpc_client::WorkerEventHandler = Arc::new(move |ev| {
                    let _ = app_handle_for_action_bus.emit(
                        commands::dispatch::JARVIS_EVENT_NAME,
                        &ev,
                    );
                });
                let action_bus = workers::action_bus::ActionBus::new(
                    Arc::downgrade(&workers_for_setup),
                    Arc::clone(&db_for_setup),
                    Some(Arc::clone(&gateway_for_setup)),
                    Some(action_bus_sink),
                );
                let action_bus_for_ret = Arc::clone(&action_bus);
                workers_for_setup
                    .set_reverse_handler(
                        workers::reverse_rpc::build_composite_reverse_rpc_handler_with_bus(
                            db_for_setup,
                            gateway_for_setup,
                            Some(action_bus),
                        ),
                    )
                    .await;
                workers_for_setup
                    .set_event_handler(Arc::new(move |ev| {
                        let _ = app_handle_for_worker_ev.emit(
                            commands::dispatch::JARVIS_EVENT_NAME,
                            &ev,
                        );
                    }))
                    .await;
                let loopback = protocol::loopback::LoopbackHandle::start_with_roots(
                    root_for_loopback,
                    resource_for_loopback,
                )
                .await
                .map_err(|err| Box::new(err) as Box<dyn std::error::Error>)?;
                let preview = process::preview_server::PreviewServerHandle::start(
                    initial_preview_root,
                )
                .await
                .map_err(|err| Box::new(err) as Box<dyn std::error::Error>)?;
                Ok::<_, Box<dyn std::error::Error>>((action_bus_for_ret, loopback, preview))
            })?;

            let sentinel_watchdog = sentinel::watchdog_store::SentinelWatchdog::open(
                &project_root,
                Arc::clone(&sentinel_scheduler),
            );
            let workflow_engine = workflows::WorkflowEngine::open(
                project_root.clone(),
                Arc::clone(&db),
                Arc::clone(&permission_gateway),
                Some(Arc::clone(&worker_supervisor)),
                Some(Arc::clone(&study_store)),
            );
            action_bus_ref.set_workflow_engine(&workflow_engine);
            workflow_engine.set_action_bus(&action_bus_ref);
            let app_handle_for_wf = app.handle().clone();
            workflow_engine.monitor.set_ui_emitter(Arc::new(move |payload| {
                let _ = app_handle_for_wf.emit(commands::dispatch::JARVIS_EVENT_NAME, &payload);
            }));
            let wf_for_bg = Arc::clone(&workflow_engine);
            tauri::async_runtime::spawn(async move {
                wf_for_bg.start_background().await;
            });
            let wf_for_webhook = Arc::clone(&workflow_engine);
            loopback.set_webhook_handler(Arc::new(move |req| {
                let engine = Arc::clone(&wf_for_webhook);
                Box::pin(async move {
                    let launched = engine
                        .triggers
                        .dispatch_webhook(
                            &req.hook_name,
                            &req.hmac_key,
                            req.signature.as_deref(),
                            req.idempotency_key.as_deref(),
                            req.body,
                            &req.raw_body,
                        )
                        .await?;
                    Ok(launched.len())
                })
            }));
            let study_imports = Arc::new(commands::study_import::StudyImportRegistry::new(
                project_root.clone(),
            ));
            let _ = commands::study_import::cleanup_stale_staged_imports(
                &project_root,
                commands::study_import::STALE_IMPORT_FILE_MAX_AGE,
            );
            let ollama_manager = Arc::new(process::ollama_manager::OllamaManager::new(
                process::ollama_manager::OllamaManagerConfig::from_env(&project_root),
            ));
            let proactive_runtime = commands::proactive::ProactiveRuntimeState::open(
                project_root.clone(),
                Arc::clone(&db),
                Arc::clone(&study_store),
                Arc::clone(&sentinel_scheduler),
                Arc::clone(&sentinel_watchdog),
            );
            let mcp_hub = mcp::registry::McpHubState::open(
                Arc::clone(&db),
                Arc::clone(&permission_gateway),
                Arc::clone(&worker_supervisor),
            );
            action_bus_ref.set_mcp_hub(&mcp_hub);
            let mcp_oauth = mcp::oauth::McpOAuthState::new(Arc::clone(&mcp_hub));
            let app_handle_for_oauth = app.handle().clone();
            let mcp_for_oauth_state = Arc::clone(&mcp_hub);
            tauri::async_runtime::block_on(mcp_oauth.set_notifier(Arc::new(move |ev| {
                let _ = app_handle_for_oauth.emit(commands::mcp::JARVIS_MCP_OAUTH_EVENT, &ev);
                let h = app_handle_for_oauth.clone();
                let hub_ref = Arc::clone(&mcp_for_oauth_state);
                tauri::async_runtime::spawn(async move {
                    let connectors = hub_ref.list_connectors().await;
                    let _ = h.emit(
                        commands::mcp::JARVIS_MCP_STATE_EVENT,
                        serde_json::json!({ "connectors": connectors }),
                    );
                });
            })));
            let oauth_for_loopback = Arc::clone(&mcp_oauth);
            loopback.set_oauth_callback_handler(Arc::new(move |query| {
                let state_ref = Arc::clone(&oauth_for_loopback);
                Box::pin(async move { state_ref.handle_callback_query(&query).await })
            }));
            if !headless_worker_verify {
                commands::proactive::spawn_proactive_scheduler(
                    Arc::clone(&proactive_runtime),
                    app.handle().clone(),
                );
            }
            app.manage(commands::media::RuntimeServices {
                project_root,
                resource_root,
                db,
                study_store,
                loopback,
                preview,
                workers: worker_supervisor,
                permissions: permission_gateway,
                sentinel: sentinel_scheduler,
                sentinel_watchdog,
                workflows: workflow_engine,
                action_bus: action_bus_ref,
                study_imports,
                ollama: ollama_manager,
                proactive: proactive_runtime,
                mcp: mcp_hub,
                mcp_oauth,
                active_dispatches: Arc::new(Mutex::new(HashMap::new())),
            });
            if let Some(report_path) = std::env::var_os("JARVIS_VERIFY_BUNDLED_WORKERS_REPORT") {
                let report_path = std::path::PathBuf::from(report_path);
                let exit_after = std::env::var_os("JARVIS_EXIT_AFTER_WORKER_VERIFY").is_some();
                let app_handle = app.handle().clone();
                tauri::async_runtime::spawn(async move {
                    let services = app_handle.state::<commands::media::RuntimeServices>();
                    let sessions_count = services
                        .db
                        .list_sessions(50)
                        .await
                        .map(|s| s.len())
                        .unwrap_or(0);
                    let _ = services.study_store.refresh().await;
                    let documents_count = services.study_store.list_documents().await.len();
                    let worker_result =
                        services.workers.verify_and_boot_production_workers().await;
                    let mut final_payload = match worker_result {
                        Ok(val) => val,
                        Err(err) => serde_json::json!({
                            "status": "error",
                            "error": err.to_string(),
                        }),
                    };
                    if exit_after {
                        services.workers.shutdown_all().await;
                    }
                    let post_shutdown_pids = services.workers.live_pids();
                    if let Some(obj) = final_payload.as_object_mut() {
                        obj.insert(
                            "sessions_count".to_string(),
                            serde_json::json!(sessions_count),
                        );
                        obj.insert(
                            "documents_count".to_string(),
                            serde_json::json!(documents_count),
                        );
                        obj.insert(
                            "shutdown_requested".to_string(),
                            serde_json::json!(exit_after),
                        );
                        obj.insert(
                            "post_shutdown_live_pids".to_string(),
                            serde_json::json!(post_shutdown_pids),
                        );
                    }
                    if let Some(parent) = report_path.parent() {
                        let _ = std::fs::create_dir_all(parent);
                    }
                    if let Ok(serialized) = serde_json::to_string_pretty(&final_payload) {
                        let _ = std::fs::write(&report_path, serialized);
                    }
                    if exit_after {
                        let code = if final_payload.get("status").and_then(|v| v.as_str())
                            == Some("verified")
                        {
                            0
                        } else {
                            2
                        };
                        std::process::exit(code);
                    }
                });
            }
            Ok(())
        })
        .on_window_event(move |window, event| {
            if window.label() == "main" {
                match event {
                    tauri::WindowEvent::DragDrop(tauri::DragDropEvent::Drop { paths, .. }) => {
                        if let Some(services) =
                            window.try_state::<commands::media::RuntimeServices>()
                        {
                            services.study_imports.record_native_drop(paths);
                        }
                    }
                    tauri::WindowEvent::CloseRequested { api, .. } => {
                        if !headless_worker_verify {
                            if let Some(services) =
                                window.try_state::<commands::media::RuntimeServices>()
                            {
                                if services.proactive.is_close_to_tray() {
                                    api.prevent_close();
                                    let _ = window.hide();
                                }
                            }
                        }
                    }
                    _ => {}
                }
            }
        })
        .invoke_handler(tauri::generate_handler![
            commands::system::system_ping,
            commands::system::system_info,
            commands::system::system_open_path,
            commands::media::get_loopback_config,
            commands::media::get_media_ticket,
            commands::workers::get_worker_health,
            commands::workers::restart_worker_role,
            commands::workers::worker_system_health,
            commands::security::list_pending_permissions,
            commands::security::approve_permission_request,
            commands::security::deny_permission_request,
            commands::security::sentinel_status,
            commands::security::sentinel_tick_shadow,
            commands::storage::sqlite_list_sessions,
            commands::storage::sqlite_get_session,
            commands::storage::sqlite_create_session,
            commands::storage::sqlite_update_session_status,
            commands::storage::sqlite_list_messages,
            commands::storage::sqlite_add_message,
            commands::storage::sqlite_save_project,
            commands::storage::sqlite_list_projects,
            commands::storage::sqlite_add_compounding_rule,
            commands::storage::sqlite_get_compounding_rules,
            commands::storage::sqlite_delete_compounding_rule,
            commands::storage::sqlite_add_architecture_memory,
            commands::storage::sqlite_get_architecture_memory,
            commands::storage::sqlite_delete_architecture_memory,
            commands::storage::sqlite_add_engineering_decision,
            commands::storage::sqlite_get_engineering_decisions,
            commands::storage::sqlite_delete_engineering_decision,
            commands::storage::sqlite_list_strategic_goals,
            commands::storage::sqlite_add_strategic_goal,
            commands::storage::sqlite_list_event_logs,
            commands::storage::sqlite_append_event_log,
            commands::study::study_store_refresh,
            commands::study::study_store_list_documents,
            commands::study::study_store_get_document,
            commands::study::study_store_list_collections,
            commands::study::study_store_list_flashcards,
            commands::study_import::study_pick_and_stage_document,
            commands::study_import::study_stage_dropped_document,
            commands::vault::obsidian_get_vault_status,
            commands::vault::obsidian_pick_and_associate_vault,
            commands::vault::obsidian_remove_vault,
            commands::projects::confined_read_file,
            commands::projects::confined_write_file,
            commands::dispatch::dispatch_client_message,
            commands::dispatch::cancel_client_request,
            commands::dispatch::trigger_initial_sync,
            commands::swarm::swarm_launch,
            commands::swarm::swarm_list_runs,
            commands::swarm::swarm_get_run,
            commands::swarm::swarm_cancel_run,
            commands::swarm::swarm_llm_status,
            commands::proactive::proactive_get_state,
            commands::proactive::proactive_toggle_agent,
            commands::proactive::proactive_run_agent_now,
            commands::proactive::proactive_list_briefings,
            commands::proactive::proactive_mark_briefing_read,
            commands::proactive::proactive_mark_all_briefings_read,
            commands::proactive::proactive_set_settings,
            commands::mcp::mcp_list_catalog,
            commands::mcp::mcp_list_connectors,
            commands::mcp::mcp_upsert_connector,
            commands::mcp::mcp_remove_connector,
            commands::mcp::mcp_toggle_connector,
            commands::mcp::mcp_test_and_discover,
            commands::mcp::mcp_call_tool,
            commands::mcp::mcp_list_all_tools,
            commands::mcp::mcp_oauth_redirect_uri,
            commands::mcp::mcp_oauth_start,
            commands::memory::memory_list,
            commands::memory::memory_upsert,
            commands::memory::memory_delete,
            commands::memory::memory_toggle_pin,
            commands::memory::memory_recall,
            commands::memory::memory_get_settings,
            commands::memory::memory_set_settings,
            commands::memory::memory_clear_all,
            commands::system::ollama_diagnose_status,
            commands::system::ollama_start_service,
            commands::system::ollama_open_official_download,
            commands::system::ollama_start_model_pull,
            commands::system::ollama_cancel_model_pull,
            commands::system::ollama_get_pull_status,
        ])
        .build(tauri::generate_context!())
        .expect("error while building JARVIS OS Tauri shell");

    app.run(|app_handle, event| {
        if let tauri::RunEvent::Exit = event {
            if let Some(services) = app_handle.try_state::<commands::media::RuntimeServices>() {
                services.proactive.shutdown();
                services.workflows.shutdown();
                services.preview.shutdown();
                tauri::async_runtime::block_on(services.workers.shutdown_all());
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::permissions::path_jail::{
        resolve_confined_path, validate_open_target, ValidatedOpenTarget,
    };
    use std::fs;
    use std::path::PathBuf;

    fn make_temp_test_root(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "jarvis_path_jail_test_{name}_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(dir.join("data").join("study")).unwrap();
        fs::write(dir.join("data").join("study").join("notes.txt"), b"ok").unwrap();
        dir
    }

    #[test]
    fn shell_constants_match_stage2_identity() {
        assert_eq!(SHELL_NAME, "tauri");
        assert_eq!(APP_DISPLAY_NAME, "JARVIS OS");
    }

    #[test]
    fn build_ping_and_info_return_tauri_identity() {
        let ping = commands::system::build_ping_response("0.1.0");
        assert_eq!(ping.status, "ok");
        assert_eq!(ping.shell, "tauri");
        assert_eq!(ping.app_version, "0.1.0");
        assert!(ping.timestamp_ms > 0);

        let info = commands::system::build_system_info("0.1.0");
        assert_eq!(info.shell, "tauri");
        assert_eq!(info.app_name, "JARVIS OS");
        assert!(info.dialog_supported);
        assert!(info.native_open_supported);
    }

    #[test]
    fn path_jail_allows_http_and_confined_files_only() {
        let root = make_temp_test_root("allowed");
        let roots = vec![root.clone()];

        let https = validate_open_target(&roots, "https://example.com/docs").unwrap();
        assert_eq!(
            https,
            ValidatedOpenTarget::Url("https://example.com/docs".to_string())
        );

        let file_path = root.join("data").join("study").join("notes.txt");
        let validated = validate_open_target(&roots, &file_path.to_string_lossy()).unwrap();
        match validated {
            ValidatedOpenTarget::LocalPath(p) => assert!(p.ends_with("notes.txt")),
            other => panic!("expected LocalPath, got {other:?}"),
        }

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn path_jail_blocks_disallowed_schemes_traversal_and_reserved_names() {
        let root = make_temp_test_root("blocked");
        let roots = vec![root.clone()];

        for bad in [
            "",
            "ms-msdt:id PCWDiagnostic",
            "file:///C:/Windows/System32/cmd.exe",
            "javascript:alert(1)",
            "data:text/html,<script>alert(1)</script>",
            "https://evil.com\\backslash",
            "..\\..\\Windows\\win.ini",
            "CON",
            "nul.txt",
            "COM1.log",
            "data/study/../../outside.txt",
        ] {
            assert!(
                validate_open_target(&roots, bad).is_err(),
                "expected validate_open_target to reject {bad:?}"
            );
        }

        let non_existent_child = PathBuf::from("data/study/new_output.json");
        assert!(resolve_confined_path(&root, &non_existent_child).is_ok());

        let reserved_child = PathBuf::from("data/study/LPT1.json");
        assert!(resolve_confined_path(&root, &reserved_child).is_err());

        let _ = fs::remove_dir_all(&root);
    }
}
