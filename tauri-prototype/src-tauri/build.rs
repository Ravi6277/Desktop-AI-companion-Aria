fn main() {
    // Register app-defined commands so Tauri v2's ACL generates
    // allow-<command> permissions for capabilities/default.json.
    // Keep this list in sync with generate_handler! in src/main.rs.
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(&[
                "show_app_cmd",
                "show_overlay_cmd",
                "hide_to_tray_cmd",
                "set_click_through",
                "toggle_click_through_cmd",
                "start_drag",
                "start_resize",
                "set_size_cmd",
                "show_context_menu",
                "request_peek_cmd",
                "build_id",
                "quit_app",
                "restart_app",
            ]),
        ),
    )
    .expect("failed to run tauri-build");
}
