#pragma once
#include <windows.h>
#include <string>
#include <vector>

struct Tab;
struct FilesTarget {
    std::wstring label;
    std::vector<std::wstring> args, env;
    HANDLE guard = nullptr;
    const Tab* tab = nullptr;
    std::wstring hint;
};
// VulporynFiles: 401 path, 402 SysListView32, 403 up, 404 refresh,
// 405 toggle, 406 download (empty 407 opens picker), 407 local folder,
// 408 status, 409 cancel, 410 copy to right (Yes/No, default No),
// 411 close, 412 browse, 413 home, 421–424 right counterparts,
// 425 destination combo (index 0 = targets[1], CBN_SELCHANGE), 426 right home.
enum class FileMode { Browse, Dual, Pick, Paste };
void files_show(HWND owner, const std::vector<FilesTarget>& targets,
                FileMode mode=FileMode::Browse, const std::wstring& literal={});
void files_refresh_upload(DWORD pid, const std::wstring& folder);
void files_upload(HWND owner, const FilesTarget& target,
                  const std::vector<std::wstring>& paths, const std::wstring& folder);
bool files_in_use(const Tab* tab);
bool files_compare();
void files_toggle_compare(HWND owner);
bool files_filter(MSG* message);
bool files_can_close(HWND owner);
std::wstring files_directory(HANDLE guard, const std::wstring& hint={});
void files_sync(HWND owner);
int files_height(const Tab* tab);
bool files_workspace_panel(const Tab* tab);
bool files_area(HWND owner,const Tab* tab,RECT* screen);
const Tab* files_hit(HWND owner,POINT screen,bool activate);
bool files_resolve(const Tab* tab,FilesTarget& target);
HANDLE files_reconnect(const std::vector<std::wstring>& args, std::vector<std::wstring> env);
