use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Manager, WindowEvent};

use crate::sidecar::SidecarState;

pub fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let open_item = MenuItem::with_id(app, "open", "Open Dashboard", true, None::<&str>)?;
    let stop_all_item = MenuItem::with_id(
        app,
        "stop_containers",
        "Stop All Redroid Containers",
        true,
        None::<&str>,
    )?;
    let restart_sidecar_item = MenuItem::with_id(
        app,
        "restart_sidecar",
        "Restart Python Sidecar",
        true,
        None::<&str>,
    )?;
    let quit_item = MenuItem::with_id(app, "quit", "Quit", true, None::<&str>)?;

    let menu = Menu::with_items(
        app,
        &[
            &open_item,
            &stop_all_item,
            &restart_sidecar_item,
            &quit_item,
        ],
    )?;

    let mut builder = TrayIconBuilder::new()
        .menu(&menu)
        .tooltip("My Manager v2")
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => {
                if let Some(win) = app.get_webview_window("main") {
                    let _ = win.show();
                    let _ = win.set_focus();
                }
            }
            "stop_containers" => {
                let port = app.state::<SidecarState>().inner.lock().unwrap().config.port;
                std::thread::spawn(move || {
                    if let Ok(mut stream) =
                        std::net::TcpStream::connect(format!("127.0.0.1:{}", port))
                    {
                        use std::io::Write;
                        let req = format!(
                            "POST /api/devices/all/stop HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
                            port
                        );
                        let _ = stream.write_all(req.as_bytes());
                    }
                });
            }
            "restart_sidecar" => {
                let state = app.state::<SidecarState>();
                state.stop_sidecar();
                state.spawn_sidecar(app);
            }
            "quit" => {
                let state = app.state::<SidecarState>();
                state.shutdown();
                app.exit(0);
            }
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                let app = tray.app_handle();
                if let Some(win) = app.get_webview_window("main") {
                    let _ = win.show();
                    let _ = win.set_focus();
                }
            }
        });

    if let Some(icon) = app.default_window_icon().cloned() {
        builder = builder.icon(icon);
    }

    builder.build(app)?;
    Ok(())
}

pub fn handle_window_event(window: &tauri::Window, event: &WindowEvent) {
    if let WindowEvent::CloseRequested { api, .. } = event {
        api.prevent_close();
        let _ = window.hide();
    }
}
