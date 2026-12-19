#pragma once
#include <windows.h>
#include <wincrypt.h>
#include <string>
#include <vector>

// Resolve once, before the first PTY. Never adopt PATH, CWD or an environment
// variable as the executable for profiles, password prompts or file transfers.
namespace vpclient {
using Path = std::wstring;
struct File {
    HANDLE h;
    ~File() { if (h != INVALID_HANDLE_VALUE) CloseHandle(h); }
    bool matches(const Path& path, const char* sha) {
        h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
                        OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        BY_HANDLE_FILE_INFORMATION info{};
        if (h == INVALID_HANDLE_VALUE || !GetFileInformationByHandle(h, &info) ||
            info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT) ||
            info.nFileSizeHigh || !info.nFileSizeLow || info.nFileSizeLow > 4*1024*1024) return false;
        std::vector<BYTE> bytes(info.nFileSizeLow);
        DWORD got = 0, len = 32;
        BYTE digest[32];
        if (!ReadFile(h, bytes.data(), info.nFileSizeLow, &got, nullptr) || got != info.nFileSizeLow ||
            !CryptHashCertificate2(L"SHA256", 0, nullptr, bytes.data(), got, digest, &len) || len != 32) return false;
        constexpr char hex[] = "0123456789abcdef";
        for (auto b : digest) if (*sha++ != hex[b >> 4] || *sha++ != hex[b & 15]) return false;
        return !*sha;
    }
};
inline bool regular(const Path& path) {
    auto attrs = GetFileAttributesW(path.c_str());
    return attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY);
}
inline Path systemClient() {
    wchar_t dir[MAX_PATH]{};
    UINT n = GetSystemDirectoryW(dir, MAX_PATH);
    if (!n || n >= MAX_PATH) return {};
    auto path = Path(dir) + L"\\OpenSSH\\ssh.exe";
    return regular(path) ? path : Path{};
}
inline bool modern(const Path& path) {
    DWORD unused = 0;
    DWORD len = GetFileVersionInfoSizeW(path.c_str(), &unused);
    if (!len || len > 1024*1024) return false;
    std::vector<BYTE> bytes(len);
    VS_FIXEDFILEINFO* info = nullptr;
    UINT size = 0;
    return GetFileVersionInfoW(path.c_str(), 0, len, bytes.data()) &&
        VerQueryValueW(bytes.data(), L"\\", reinterpret_cast<void**>(&info), &size) &&
        size >= sizeof(*info) && info->dwSignature == VS_FFI_SIGNATURE &&
        info->dwFileVersionMS >= MAKELONG(4, 8); // SSH_ASKPASS_REQUIRE
}
struct Selection {
    File exe{INVALID_HANDLE_VALUE}, crypto{INVALID_HANDLE_VALUE};
    Path system = systemClient(), selected;
    bool bundled = false;
    // Keep verified files read-locked while this instance uses them.
    explicit Selection(bool force) {
        if (!force && !system.empty() && modern(system)) { selected = system; return; }
        if (!force) selected = system;
        wchar_t module[32768];
        DWORD n = GetModuleFileNameW(nullptr, module, 32768);
        if (!n || n >= 32768) return;
        Path base(module,n);
        auto sep = base.find_last_of(L"\\/");
        if (sep == Path::npos || base.find_first_of(L";\r\n\"") != Path::npos) return;
        auto dir = base.substr(0,sep+1) + L"OpenSSH";
        DWORD attr = GetFileAttributesW(dir.c_str());
        if (attr == INVALID_FILE_ATTRIBUTES || !(attr & FILE_ATTRIBUTE_DIRECTORY) ||
            (attr & FILE_ATTRIBUTE_REPARSE_POINT)) return;
        auto file = dir + L"\\ssh.exe";
        if (!exe.matches(file, "ee115a1b833261034dcb2e5b862e6571f6dcedc084c555ea0df45ae7fd42c5e0") ||
            !crypto.matches(dir + L"\\libcrypto.dll", "b4cbfd202d52ec0f094bfa328414c74b05b51234df95d2eb42e5fdb47160c9b5")) return;
        selected = file;
        bundled = true;
    }
};
inline const Selection& client(bool force = false) {
    static const Selection value(force);
    return value;
}
}
