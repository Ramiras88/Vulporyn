@echo off
setlocal
cd /d "%~dp0"
if not defined RUSTBIN set "RUSTBIN=%USERPROFILE%\.rustup\toolchains\stable-x86_64-pc-windows-msvc\bin"
call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
cl /nologo /O2 /MD /W4 /EHsc /std:c++17 /c window.cpp || exit /b 1
"%RUSTBIN%\rustc.exe" --edition 2021 -O main.rs -C link-arg=window.obj -l dwrite -l d2d1 -l user32 -o native.exe
