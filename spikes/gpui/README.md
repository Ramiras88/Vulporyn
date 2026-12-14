# Windows GPUI spike

Сборка в Git Bash из этой папки (изолированный Rust 1.100.1 MSVC, GPUI 0.2.2):

```bash
export PATH="/d/AI/Vulporyn-tools/rustup/toolchains/stable-x86_64-pc-windows-msvc/bin:/c/Program Files/Git/cmd:$PATH"
export CARGO_HOME=D:/AI/Vulporyn-tools/cargo
cargo build --release --locked
./target/release/nexus-gpui.exe 1
```

Аргумент: 1 или 10 вкладок. После READY нажать пробел. Следующий кадр запрашивается только пока Bench::busy(). Общий модуль — ../work.rs.

## Verdict: VALIDATED

На Windows 11 x64 проверены оба режима: READY → KEY 1 → DONE → KEY 2, закрытие с кодом 0. Клиентская область 960×570 при 96 DPI, 26 строк. Для повторной проверки без замера скорости: `python smoke.py 10` (Pillow, не перекрывать окно при проверке строк). Тест отправляет пробел только окну запущенного процесса и сохраняет снимок области в target/release/smoke.png при совпадении фона.
