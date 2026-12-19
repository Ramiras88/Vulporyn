@echo off
setlocal
cd /d "%~dp0"
set "PATH=D:\AI\Vulporyn-tools\rustup\toolchains\stable-x86_64-pc-windows-msvc\bin;%ProgramFiles(x86)%\Microsoft Visual Studio\Installer;%PATH%"
set "CARGO_HOME=D:\AI\Vulporyn-tools\cargo"
call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
if not defined VP_PYTHON set "VP_PYTHON=python"
rem Link the runtime into both Rust and cc-rs C++ objects (no VC Redistributable).
set "RUSTFLAGS=%RUSTFLAGS% -C target-feature=+crt-static"
"%VP_PYTHON%" -IB prepare_pty.py || exit /b 1
cargo build --config target/pty/override.toml --release %* || exit /b 1
cargo test --config target/pty/override.toml --release %*
