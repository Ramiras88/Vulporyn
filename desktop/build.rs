fn main() {
    for name in [
        "window.cpp",
        "workspaces.h",
        "workspaces.inl",
        "workspaces_ui.inl",
        "sessions_api.h",
        "sessions_ui.inl",
        "search_ui.inl",
        "keys.h",
        "file_drop.h",
        "file_paths.h",
        "manual_child.h",
        "ssh_client.h",
        "window_state.h",
        "upload.cpp",
        "upload_ui.cpp",
        "files_ui.cpp",
        "edit_engine.inl",
        "edit_text.h",
        "edit_ui.inl",
        "files_ui.h",
        "transfers.h",
        "resume.h",
        "../shared/queue.h",
        "remote_engine.inl",
        "ssh_ui.cpp",
        "credentials.cpp",
        "jade.ico",
        "app.rc",
    ] {
        println!("cargo:rerun-if-changed={name}");
    }
    let mut b = cc::Build::new();
    b.cpp(true)
        .std("c++17")
        .flag("/utf-8")
        .flag("/EHsc")
        .file("window.cpp")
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
        "comctl32", "uxtheme", "ole32", "uuid", "crypt32", "version",
    ] {
        println!("cargo:rustc-link-lib={lib}");
    }
}
