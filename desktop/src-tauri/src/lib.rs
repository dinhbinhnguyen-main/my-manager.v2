mod host_tools;
mod sidecar;
mod tray;

use tauri::Manager;

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_opener::init())
        .setup(|app| {
            let sidecar = sidecar::SidecarState::new(app.handle());
            sidecar.start_and_watch(app.handle().clone());
            app.manage(sidecar);
            tray::setup_tray(app.handle())?;
            Ok(())
        })
        .on_window_event(|window, event| {
            tray::handle_window_event(window, event);
        })
        .invoke_handler(tauri::generate_handler![
            sidecar::get_sidecar_config,
            sidecar::set_python_path,
            sidecar::restart_sidecar,
            host_tools::check_host_environment,
            host_tools::open_in_file_manager,
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application")
        .run(|app_handle, event| {
            if let tauri::RunEvent::ExitRequested { .. } | tauri::RunEvent::Exit = event {
                let state = app_handle.state::<sidecar::SidecarState>();
                state.shutdown();
            }
        });
}
