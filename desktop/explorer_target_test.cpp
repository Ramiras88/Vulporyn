// Headless policy and injected Shell tests. Never inspect a live HWND or Shell.
#define NOMINMAX
#define UNICODE
#include <cstdio>
#include <cstdlib>
#include <vector>
#include "explorer_target.h"

// Force link checks for production entry points without calling them.
bool (*volatile explorer_candidate)(POINT)=explorer_target::candidate;
bool (*volatile explorer_resolve)(POINT,explorer_target::Target&)=explorer_target::resolve;
bool (*volatile explorer_unchanged)(const explorer_target::Target&,POINT)=explorer_target::unchanged;

namespace {
using namespace explorer_target;
int checks=0;
#define CHECK(x) do { ++checks; if(!(x)){ std::fprintf(stderr,"FAIL line %d: %s\n",__LINE__,#x); std::exit(1); } } while(false)

void path_policy(){
    using detail::ordinary;
    for(auto path:{LR"(D:\)",LR"(d:\Документы\Old files.1)",LR"(F:\COM10\a.b\📁)"})
        CHECK(ordinary(path));
    for(auto path:{L"",L"D:",L"D:relative",L"D:/folder",LR"(\folder)",LR"(1:\folder)",
        LR"(\\host\share)",LR"(\\?\D:\data)",LR"(\\.\PhysicalDrive0)",LR"(\??\D:\x)",
        LR"(shell:Downloads)",L"file:///D:/a",LR"(D:\a:stream)",LR"(D:\a\\b)",LR"(D:\a\)",
        LR"(D:\.\b)",LR"(D:\a\..\b)",LR"(D:\a.\b)",LR"(D:\a \b)",LR"(D:\a/b)",
        LR"(D:\a\CON )",LR"(D:\nul.txt)",LR"(D:\conOUT$)",LR"(D:\a\AuX .ext\b)",
        LR"(D:\com1)",LR"(D:\LPT².dat)",LR"(D:\*bad)",L"D:\\line\n2",L"D:\\x\u202Ey"})
        CHECK(!ordinary(path));
    CHECK(!ordinary(std::wstring(L"D:\\ok\0bad",9)));
    CHECK(!ordinary(L"D:\\"+std::wstring(256,L'a')));
}

void folder_policy(){
    CHECK(detail::local_drive(DRIVE_FIXED,LR"(\Device\HarddiskVolume12)"));
    CHECK(!detail::local_drive(DRIVE_REMOTE,LR"(\Device\HarddiskVolume12)"));
    CHECK(!detail::local_drive(DRIVE_FIXED,LR"(\??\D:\subst)"));
    CHECK(!detail::local_drive(DRIVE_FIXED,LR"(\Device\HarddiskVolume1\other)"));
    CHECK(!detail::local_drive(DRIVE_FIXED,LR"(\Device\Mup\share)"));
    CHECK(detail::directory(FILE_ATTRIBUTE_DIRECTORY));
    CHECK(!detail::directory(FILE_ATTRIBUTE_NORMAL));
    CHECK(!detail::directory(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT));
    CHECK(!detail::directory(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_OFFLINE));
    CHECK(!same_folder(Target{}));
    // Read-only native control confined to the isolated build directory.
    wchar_t cwd[MAX_PATH]{};
    DWORD n=GetCurrentDirectoryW(MAX_PATH,cwd);
    CHECK(n && n<MAX_PATH);
    Target t;
    t.path=cwd;
    CHECK(detail::identify(t));
    CHECK(same_folder(t));
    CHECK(t.ids.size()>=2);
    auto copy=t;
    copy.ids.front().VolumeSerialNumber^=1;
    CHECK(!same_folder(copy));
    copy=t;
    copy.ids.back().FileId.Identifier[15]^=1;
    CHECK(!same_folder(copy));
    copy=t;
    copy.ids.pop_back();
    CHECK(!same_folder(copy));
    copy.path=t.path+L"\\explorer_target_test.exe";
    CHECK(!detail::identify(copy));
    CHECK(copy.ids.empty());
}

HWND win(UINT_PTR n){return reinterpret_cast<HWND>(n);}
struct Tab {
    HWND root=win(1), view=win(2);
    DWORD pid=7;
    bool visible=true;
    std::wstring path;
};
struct FakeShell {
    std::vector<Tab> tabs;
    bool hit=true, live=true, background=true, complete=true, stale=false;
    int hits=0, enumerations=0, reads=0;
    bool locate(POINT,Target& t){
        ++hits;
        t.root=win(1); t.view=win(2); t.pid=7; t.surface=win(3);
        return hit;
    }
    bool valid(const Target& t,POINT,bool release){
        return live && t.root==win(1) && t.view==win(2) && t.pid==7 && t.surface==win(3) && (!release || hit);
    }
    bool blank(const Target&,POINT){return background;}
    template<class Visit> bool enumerate(HWND,Visit visit){
        ++enumerations;
        for(const auto& row:tabs){
            if(!visit(row.root,row.view,row.pid,row.visible,[&](std::wstring& path){
                ++reads; path=row.path; return !path.empty();
            })) return false;
        }
        if(stale) live=false;
        return complete;
    }
};

void shell_policy(){
    CHECK(detail::list_background(UIA_ListControlTypeId,7,7));
    CHECK(!detail::list_background(UIA_ListItemControlTypeId,7,7));
    CHECK(!detail::list_background(UIA_HeaderControlTypeId,7,7));
    CHECK(!detail::list_background(UIA_ListControlTypeId,8,7));
    FakeShell shell;
    Target out;
    POINT pt{-12,111};
    auto drop=[&]{return detail::inspect(shell,pt,nullptr,out);};
    shell.hit=false;
    CHECK(!drop() && !shell.enumerations);
    shell.hit=true; shell.live=false;
    CHECK(!drop() && !shell.enumerations);
    shell.live=true; shell.background=false;
    CHECK(!drop() && !shell.enumerations);
    shell.background=true;
    CHECK(!drop());
    wchar_t cwd[MAX_PATH]{};
    CHECK(GetCurrentDirectoryW(MAX_PATH,cwd)>0);
    Tab valid; valid.path=cwd;
    shell.tabs={{win(8),win(2),7,true,L""},{win(1),win(4),7,false,L""},valid};
    CHECK(drop() && out.path==cwd && out.view==valid.view && shell.reads==1);
    const Target initial=out;
    shell.hit=false; shell.background=false; // modal obscures the original point
    int hits=shell.hits;
    auto recheck=[&]{return detail::inspect(shell,pt,&initial,out);};
    CHECK(recheck() && shell.hits==hits);
    shell.tabs.back().view=win(5);
    CHECK(!recheck());
    shell.tabs.back()=valid; shell.tabs.back().visible=false;
    CHECK(!recheck());
    shell.tabs.back()=valid; shell.tabs.back().pid=8;
    CHECK(!recheck());
    shell.tabs.back()=valid; shell.tabs.back().root=win(6);
    CHECK(!recheck());
    shell.tabs.back()=valid; shell.tabs.back().path.clear();
    CHECK(!recheck());
    shell.tabs.back().path=LR"(\\host\share)";
    CHECK(!recheck());
    shell.tabs.back()=valid; shell.tabs.back().path+=L"\\another";
    CHECK(!recheck());
    shell.tabs.back()=valid; shell.tabs.push_back(valid);
    CHECK(!recheck()); // duplicate, even if both report the same path
    shell.tabs.pop_back(); shell.complete=false;
    CHECK(!recheck() && out.path.empty());
    shell.complete=true; shell.stale=true;
    CHECK(!recheck());
    int count=shell.enumerations;
    CHECK(!recheck() && shell.enumerations==count);
}
} // namespace

int main(){
    path_policy();
    folder_policy();
    shell_policy();
    std::printf("explorer_target: %d checks passed (offline)\n",checks);
}
