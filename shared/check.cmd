@echo off
setlocal
cd /d "%~dp0"
set "TEMP=D:\AI\Hermes\cache\scratch"
set "TMP=%TEMP%"
set "PATH=D:\AI\Vulporyn-tools\rustup\toolchains\stable-x86_64-pc-windows-msvc\bin;%ProgramFiles(x86)%\Microsoft Visual Studio\Installer;%PATH%"
call "%ProgramFiles%\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat" >nul || exit /b 1
if not exist target mkdir target
cl /nologo /std:c++17 /EHsc /W4 /WX /utf-8 /Fotarget\queue.obj /Fetarget\queue.exe queue_test.cpp || exit /b 1
target\queue.exe || exit /b 1
rustc --edition 2021 --test palette.rs -o target\palette.exe || exit /b 1
target\palette.exe
