// The builder generates payload.inc and matching RCDATA from a fixed file list.
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0A00
#include <windows.h>
#include <bcrypt.h>
#include <array>
#include <string>

using std::wstring;
extern "C" LONG WINAPI RtlGetVersion(OSVERSIONINFOW*);

namespace {
constexpr wchar_t folder[] = L"Vulporyn 0.0.42";
struct Resource {
    WORD id;
    const wchar_t* name;
    DWORD size;
    BYTE digest[32];
};
constexpr Resource files[] = {
#include "payload.inc"
};

bool supported() {
    OSVERSIONINFOW os{};
    os.dwOSVersionInfoSize = sizeof(os);
    return RtlGetVersion(&os) == 0 && os.dwMajorVersion >= 10 && os.dwBuildNumber >= 17763;
}

// Keep handles until commit. On failure mark only our own objects for deletion,
// in reverse order. Never walk or recursively delete a directory by name.
struct Handle {
    HANDLE value = INVALID_HANDLE_VALUE;
    bool rollback = false;
    Handle() = default;
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    ~Handle() {
        if (value == INVALID_HANDLE_VALUE) return;
        if (rollback) {
            FILE_DISPOSITION_INFO remove{TRUE};
            SetFileInformationByHandle(value, FileDispositionInfo, &remove, sizeof(remove));
        }
        CloseHandle(value);
    }

    DWORD directory(const wstring& path, bool create) {
        if (create && !CreateDirectoryW(path.c_str(), nullptr)) return GetLastError();
        value = CreateFileW(path.c_str(), FILE_READ_ATTRIBUTES | (create ? DELETE : 0),
                            FILE_SHARE_READ | FILE_SHARE_WRITE, nullptr, OPEN_EXISTING,
                            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
        if (value == INVALID_HANDLE_VALUE) return GetLastError();
        FILE_ATTRIBUTE_TAG_INFO info{};
        if (!GetFileInformationByHandleEx(value, FileAttributeTagInfo, &info, sizeof(info)))
            return GetLastError();
        if (!(info.FileAttributes & FILE_ATTRIBUTE_DIRECTORY) ||
            (info.FileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)) return ERROR_BAD_PATHNAME;
        rollback = create;
        return ERROR_SUCCESS;
    }
};

DWORD install(const wstring& dest) {
    if (!supported()) return ERROR_OLD_WIN_VERSION;
    if (dest.size() + 24 >= MAX_PATH) return ERROR_FILENAME_EXCED_RANGE;
    if (dest.size() < 4 || dest.compare(1, 2, L":\\") || dest.find_first_of(L"/:*?\"<>|;\r\n", 2) != wstring::npos)
        return ERROR_BAD_PATHNAME;
    const UINT drive = GetDriveTypeW(dest.substr(0, 3).c_str());
    if (drive != DRIVE_FIXED && drive != DRIVE_REMOVABLE) return ERROR_BAD_PATHNAME;

    // Pin each ancestor without FILE_SHARE_DELETE. Do not follow junctions.
    Handle parents[MAX_PATH];
    size_t count = 0;
    for (size_t start = 3;;) {
        const size_t end = dest.find(L'\\', start);
        if (end == wstring::npos) {
            if (dest.substr(start) != folder) return ERROR_BAD_PATHNAME;
            break;
        }
        if (start == end || dest[end-1] == L'.' || dest[end-1] == L' ') return ERROR_BAD_PATHNAME;
        if (DWORD err = parents[count++].directory(dest.substr(0, end), false)) return err;
        start = end + 1;
    }
    Handle app, ssh;
    if (DWORD err = app.directory(dest, true)) return err;
    if (DWORD err = ssh.directory(dest + L"\\OpenSSH", true)) return err;
    Handle output[std::size(files)];
    for (size_t i = 0; i < std::size(files); ++i) {
        const auto& file = files[i];
        HRSRC res = FindResourceW(nullptr, MAKEINTRESOURCEW(file.id), RT_RCDATA);
        if (!res || SizeofResource(nullptr, res) != file.size) return ERROR_INVALID_DATA;
        BYTE* data = static_cast<BYTE*>(LockResource(LoadResource(nullptr, res)));
        BYTE hash[32];
        if (!data || BCryptHash(BCRYPT_SHA256_ALG_HANDLE, nullptr, 0, data, file.size, hash, sizeof(hash)) < 0 ||
            memcmp(hash, file.digest, sizeof(hash))) return ERROR_CRC;
        auto& out = output[i];
        out.value = CreateFileW((dest + L"\\" + file.name).c_str(), GENERIC_WRITE | DELETE, 0,
                                nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (out.value == INVALID_HANDLE_VALUE) return GetLastError();
        out.rollback = true;
        DWORD written = 0;
        if (!WriteFile(out.value, data, file.size, &written, nullptr)) return GetLastError();
        if (written != file.size) return ERROR_WRITE_FAULT;
        if (!FlushFileBuffers(out.value)) return GetLastError();
    }
    for (auto& out : output) out.rollback = false;
    ssh.rollback = app.rollback = false;
    return ERROR_SUCCESS;
}
} // namespace

#ifdef VP_SETUP_SMOKE
int wmain(int argc, wchar_t** argv) try {
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX);
    #include "smoke_root.inc"
    if (argc != 2 || wcsncmp(argv[1], prefix, std::size(prefix)-1)) return ERROR_ACCESS_DENIED;
    return static_cast<int>(install(argv[1]));
} catch (...) { return ERROR_OUTOFMEMORY; }
#else
#include <shobjidl.h>
#include <wrl/client.h>

namespace {
constexpr wchar_t title[] = L"Установка Vulporyn 0.0.42";

HRESULT choose(wstring& dest) {
    using Microsoft::WRL::ComPtr;
    ComPtr<IFileOpenDialog> dialog;
    HRESULT hr = CoCreateInstance(CLSID_FileOpenDialog, nullptr, CLSCTX_INPROC_SERVER,
                                  IID_PPV_ARGS(&dialog));
    if (FAILED(hr)) return hr;
    FILEOPENDIALOGOPTIONS options{};
    if (FAILED(hr = dialog->GetOptions(&options)) ||
        FAILED(hr = dialog->SetOptions(options | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM |
                                       FOS_PATHMUSTEXIST | FOS_DONTADDTORECENT | FOS_NOCHANGEDIR |
                                       FOS_NOTESTFILECREATE)) ||
        FAILED(hr = dialog->SetTitle(L"Где создать новую папку «Vulporyn 0.0.42»?")) ||
        FAILED(hr = dialog->SetOkButtonLabel(L"Выбрать папку")) ||
        FAILED(hr = dialog->Show(nullptr))) return hr;
    ComPtr<IShellItem> item;
    if (FAILED(hr = dialog->GetResult(&item))) return hr;
    PWSTR path = nullptr;
    if (FAILED(hr = item->GetDisplayName(SIGDN_FILESYSPATH, &path))) return hr;
    dest = path;
    CoTaskMemFree(path);
    if (dest.empty()) return E_INVALIDARG;
    if (dest.back() != L'\\') dest += L'\\';
    dest += folder;
    return S_OK;
}

const wchar_t* reason(DWORD error) {
    switch (error) {
        case ERROR_FILE_EXISTS:
        case ERROR_ALREADY_EXISTS: return L"Файл или папка с этим именем уже есть. Перезапись запрещена.";
        case ERROR_ACCESS_DENIED: return L"Нет доступа к записи. Выберите папку, где можно создавать файлы.";
        case ERROR_FILENAME_EXCED_RANGE: return L"Путь слишком длинный. Выберите папку ближе к корню диска.";
        case ERROR_BAD_PATHNAME: return L"Выберите папку на локальном диске без ссылок, точек подключения и знака «;».";
        case ERROR_DISK_FULL: return L"На диске недостаточно места.";
        default: return L"Не удалось записать файлы. Проверьте путь, права доступа и место на диске.";
    }
}

int setup() {
    for (;;) {
        wstring dest;
        HRESULT hr = choose(dest);
        if (hr == HRESULT_FROM_WIN32(ERROR_CANCELLED)) return ERROR_CANCELLED;
        if (FAILED(hr)) {
            MessageBoxW(nullptr, L"Не удалось открыть окно выбора или получить путь к папке.", title, MB_ICONERROR);
            return 1;
        }
        wstring text = L"Создать новую папку и установить в неё программу?\n\n" + dest +
                       L"\n\n«Нет» — выбрать другое место.";
        int answer = MessageBoxW(nullptr, text.c_str(), title, MB_YESNOCANCEL | MB_ICONQUESTION);
        if (answer == IDNO) continue;
        if (answer != IDYES) return ERROR_CANCELLED;
        DWORD error = install(dest);
        if (!error) {
            text = L"Vulporyn установлен.\n\n" + dest +
                   L"\n\nЗапуск: откройте vulporyn.exe в этой папке.\n"
                   L"Удаление: закройте Vulporyn и удалите эту папку.\n"
                   L"Настройки приложения в профиле Windows сохранятся.";
            MessageBoxW(nullptr, text.c_str(), title, MB_ICONINFORMATION);
            return 0;
        }
        if (error == ERROR_CRC || error == ERROR_INVALID_DATA) {
            MessageBoxW(nullptr, L"Нарушена целостность установщика. Получите исправную копию.", title, MB_ICONERROR);
            return 1;
        }
        text = wstring(reason(error)) + L"\n\n" + dest + L"\nКод ошибки: " + std::to_wstring(error) +
               L"\n\nВыбрать другое место?";
        if (MessageBoxW(nullptr, text.c_str(), title, MB_YESNO | MB_ICONWARNING) != IDYES) return 1;
    }
}
} // namespace

int WINAPI wWinMain(HINSTANCE, HINSTANCE, PWSTR, int) {
    if (!supported()) {
        MessageBoxW(nullptr, L"Требуется Windows 10 версии 1809 или новее либо Windows 11 (x64).", title, MB_ICONERROR);
        return ERROR_OLD_WIN_VERSION;
    }
    if (FAILED(CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED | COINIT_DISABLE_OLE1DDE))) {
        MessageBoxW(nullptr, L"Не удалось подготовить окно выбора папки.", title, MB_ICONERROR);
        return 1;
    }
    int result = 1;
    try { result = setup(); }
    catch (...) { MessageBoxW(nullptr, L"Не удалось завершить установку.", title, MB_ICONERROR); }
    CoUninitialize();
    return result;
}
#endif
