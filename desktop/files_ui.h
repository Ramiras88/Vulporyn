#pragma once
#include <windows.h>
#include <string>
#include <vector>

struct Tab;
namespace diffdock {
// UI-thread only, one viewer for the source page, including both split panes.
inline const Tab* anchor = nullptr;
inline bool reading = false;
inline float height(float h) {
    float want = reading ? h * .58f : 153.f;
    if (want > 520.f) want = 520.f;
    if (want < 150.f) want = 150.f;
    float room = h - 96.f;
    if (room < 150.f) room = h - 30.f;
    return room <= 0 ? 0 : (want < room ? want : room);
}
}
// Window thread only. The lock owner must check both terminals of a split.
bool tabInputLocked(const Tab* terminal);
bool tabLockBusy(const Tab* terminal);

namespace files {
inline constexpr auto readOnly=L"Только просмотр: вкладка заблокирована или закрыта.";

// UI-thread reservations span nested message loops and modeless upload reviews.
// Reviews can close out of order. Neither workers nor their callbacks read tabs.
struct Pending {
    const Tab *from, *to;
    explicit Pending(const Tab* a,const Tab* b=nullptr):from(a),to(b),next(first){first=this;}
    Pending(const Pending&)=delete;
    Pending& operator=(const Pending&)=delete;
    ~Pending(){
        auto link=&first;
        while(*link!=this)link=&(*link)->next;
        *link=next;
    }
    static bool uses(const Tab* tab){
        for(auto p=first;p;p=p->next)if(p->from==tab || p->to==tab)return true;
        return false;
    }
private:
    inline static Pending* first=nullptr;
    Pending* next;
};
}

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
bool files_resolve(const Tab* tab,FilesTarget& target,bool listing=false);
HANDLE files_reconnect(const std::vector<std::wstring>& args, std::vector<std::wstring> env, const Tab*& bound);
