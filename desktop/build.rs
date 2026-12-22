fn main() {
    for name in [
        "window.cpp",
        "portable.h",
        "portable_ui.inl",
        "portable_store.cpp",
        "portable_settings.inl",
        "portable_keys.h",
        "monitor_ui.inl",
        "history_ui.inl",
        "updates_ui.inl",
        "../linux/desktop/vp_update_key.py",
        "../linux/desktop/vp_history_probe.py",
        "../linux/desktop/vp_monitor_probe.py",
        "workspaces.h",
        "workspaces.inl",
        "workspaces_ui.inl",
        "sessions_api.h",
        "sessions_ui.inl",
        "search_ui.inl",
        "completion_ui.inl",
        "commands.h",
        "commands_target.inl",
        "commands_ui.inl",
        "suggest_ui.inl",
        "../linux/desktop/suggestions.tsv",
        "keys.h",
        "file_drop.h",
        "file_paths.h",
        "manual_child.h",
        "ssh_client.h",
        "window_state.h",
        "retry.h",
        "retry_ui.inl",
        "upload.cpp",
        "upload_ui.cpp",
        "files_ui.cpp",
        "explorer_target.h",
        "edit_engine.inl",
        "edit_text.h",
        "edit_ui.inl",
        "diff_text.h",
        "diff_ui.inl",
        "diff_read.inl",
        "files_ui.h",
        "transfers.h",
        "resume.h",
        "../shared/queue.h",
        "remote_engine.inl",
        "ssh_ui.cpp",
        "ssh_import.h",
        "ssh_import_ui.inl",
        "credentials.cpp",
        "jade.ico",
        "app.rc",
    ] {
        println!("cargo:rerun-if-changed={name}");
    }
    let mut b = cc::Build::new();
    b.cpp(true)
        .define("VP_PORTABLE", "1")
        .std("c++17")
        .flag("/utf-8")
        .flag("/EHsc")
        .file("window.cpp")
        .file("portable_store.cpp")
        .file("upload.cpp")
        .file("upload_ui.cpp")
        .file("files_ui.cpp")
        .file("credentials.cpp")
        .file("ssh_ui.cpp")
        .compile("window");
    let out = std::env::var("OUT_DIR").unwrap() + "/app.res";
    assert!(std::process::Command::new("rc.exe")
        .args(["/nologo", "/fo", &out, "app.rc"])
        .status()
        .unwrap()
        .success());
    println!("cargo:rustc-link-arg={out}");
    for lib in [
        "user32", "dwrite", "d2d1", "gdi32", "dwmapi", "shell32", "credui", "advapi32", "comdlg32",
        "comctl32", "uxtheme", "ole32", "oleaut32", "uuid", "crypt32", "version", "bcrypt",
    ] {
        println!("cargo:rustc-link-lib={lib}");
    }
}
