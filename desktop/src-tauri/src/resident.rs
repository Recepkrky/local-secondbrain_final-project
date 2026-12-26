use tauri::{
    AppHandle, Manager,
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
};

pub fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

#[cfg(target_os = "linux")]
fn linux(app: &AppHandle) -> std::io::Result<()> {
    use std::os::unix::net::{UnixListener, UnixStream};
    let dir = app.path().app_config_dir().map_err(std::io::Error::other)?;
    std::fs::create_dir_all(&dir)?;
    let socket = dir.join(if cfg!(debug_assertions) {
        "dev.sock"
    } else {
        "core.sock"
    });
    match UnixStream::connect(&socket) {
        Ok(_) => std::process::exit(0),
        Err(e) if e.kind() == std::io::ErrorKind::ConnectionRefused => {
            std::fs::remove_file(&socket)?
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => (),
        Err(e) => return Err(e),
    }
    let listener = UnixListener::bind(socket)?;
    let handle = app.clone();
    std::thread::spawn(move || {
        while listener.accept().is_ok() {
            show(&handle);
        }
    });
    // Development builds need a live Vite server and must never replace the login entry.
    if !cfg!(debug_assertions) {
        let autostart = app
            .path()
            .config_dir()
            .map_err(std::io::Error::other)?
            .join("autostart");
        std::fs::create_dir_all(&autostart)?;
        let exe = std::env::var_os("APPIMAGE")
            .map(std::path::PathBuf::from)
            .unwrap_or(std::env::current_exe()?);
        let path = exe
            .to_string_lossy()
            .replace('%', "%%")
            .replace('"', "\\\"");
        let entry = autostart.join("com.localsecondbrain.desktop.desktop");
        if !std::fs::read_to_string(&entry)
            .unwrap_or_default()
            .lines()
            .any(|l| matches!(l, "Hidden=true" | "X-GNOME-Autostart-enabled=false"))
        {
            std::fs::write(
                entry,
                format!(
                    "[Desktop Entry]\nType=Application\nName=Core\nExec=\"{path}\" --background\nTerminal=false\n"
                ),
            )?;
        }
    }
    Ok(())
}

pub fn setup(app: &AppHandle) -> tauri::Result<()> {
    #[cfg(target_os = "linux")]
    if let Err(err) = linux(app) {
        eprintln!("Core startup integration: {err}");
    }
    let open = MenuItem::with_id(app, "open", "Open Core", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "Quit Core", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &quit])?;
    TrayIconBuilder::new()
        .icon(app.default_window_icon().expect("Core icon").clone())
        .menu(&menu)
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => show(app),
            "quit" => app.exit(0),
            _ => (),
        })
        .build(app)?;
    if std::env::args().any(|arg| arg == "--background") {
        if let Some(window) = app.get_webview_window("main") {
            window.hide()?;
        }
    }
    Ok(())
}
