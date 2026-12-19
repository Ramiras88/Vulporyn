// Exercise native list capture and real window hit-testing with synthetic UI rows.
// This complements, not replaces, two-server integration tests.
#include "files_ui.cpp"
#include <cassert>
#include <cstdio>
struct Tab {int side;};
bool tabInputLocked(const Tab* t){return !t;}
static Tab tabs14[]={{0},{1}};
static bool activated=false,asked=false;
static HWND source,destination;
bool files_area(HWND w,const Tab* t,RECT* r){GetWindowRect(w,r);r->top+=30;int x=(r->left+r->right)/2;if(t->side)r->left=x;else r->right=x;return true;}
const Tab* files_hit(HWND w,POINT p,bool activate){RECT r;GetWindowRect(w,&r);if(!PtInRect(&r,p))return nullptr;if(activate)activated=true;return &tabs14[p.x>(r.left+r.right)/2];}
void files_upload(HWND,const FilesTarget&,const std::vector<std::wstring>&,const std::wstring&){assert(false);}
bool files_resolve(const Tab* t,FilesTarget& out,bool){
    if(t!=&tabs14[0])return false;
    out={L"A",{L"test"},{},OpenProcess(SYNCHRONIZE|PROCESS_QUERY_LIMITED_INFORMATION,FALSE,GetCurrentProcessId()),t};
    return out.guard!=nullptr;
}
extern "C" int edit_run(const wchar_t* const*,int,const wchar_t* const*,int,HANDLE,const wchar_t*,int,
    const char*,int,const char*,int,void*,bool(*)(void*),void(*)(void*,const char*,int),wchar_t*,int){assert(false);return 2;}
extern "C" int remote_checked(const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t*,void* ctx,bool(*)(void*,U64,U64,int,int,const wchar_t*),bool(*entry)(void*,const wchar_t*,U64,int),wchar_t*,int,bool,Resolver,const int* kinds){
#ifdef VP_TEST_EXPLORER
    if(kinds){
        // A job must pin its reviewed directory across channel setup, even
        // before the per-file checks in the real local sink take over.
        auto& job=*static_cast<Job*>(ctx);
        assert(job.localDrop && job.dest==job.localDrop->path);
        HANDLE competing=CreateFileW(job.dest.c_str(),DELETE,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
            nullptr,OPEN_EXISTING,FILE_FLAG_BACKUP_SEMANTICS,nullptr);
        assert(competing==INVALID_HANDLE_VALUE && GetLastError()==ERROR_SHARING_VIOLATION);
        return 0;
    }
#endif
    assert(!kinds); // Directory reads only outside the explicit worker probe.
    assert(entry);entry(ctx,L"/data",0,3);entry(ctx,L"folder",0,1);entry(ctx,L"sample",5,0);return 0;
}
void pump(){MSG msg;while(PeekMessage(&msg,nullptr,0,0,PM_REMOVE)){TranslateMessage(&msg);DispatchMessage(&msg);}}
VOID CALLBACK decline(HWND,UINT,UINT_PTR timer,DWORD){auto w=GetActiveWindow();wchar_t name[64]{};GetClassName(w,name,64);if(!wcscmp(name,L"#32770") && (GetWindow(w,GW_OWNER)==source||GetWindow(w,GW_OWNER)==destination)){asked=true;KillTimer(nullptr,timer);PostMessage(w,WM_COMMAND,IDNO,0);}}
int main(){
    SetProcessDPIAware();WNDCLASSW wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=DefWindowProcW;wc.lpszClassName=L"PrivateFilesHitTest";assert(RegisterClassW(&wc));auto main=CreateWindowW(wc.lpszClassName,L"Private fixture",WS_POPUP|WS_VISIBLE,35,60,900,570,nullptr,nullptr,GetModuleHandle(nullptr),nullptr);assert(main);
    HANDLE guard=OpenProcess(SYNCHRONIZE|PROCESS_QUERY_LIMITED_INFORMATION,FALSE,GetCurrentProcessId());assert(guard);
    FilesTarget a{L"A",{L"test"},{},guard,&tabs14[0]},b{L"B",{L"test"},{},guard,&tabs14[1]};
    files_show(main,{a,b});files_show(main,{b,a});assert(panels.size()==2);auto left=panels[0],right=panels[1];source=left->h;destination=right->h;
    for(int i=0;i<100 && (left->job||right->job);i++){pump();Sleep(10);}assert(!left->job&&!right->job);
    SetWindowPos(main,HWND_TOPMOST,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE);pump();
    ListView_SetItemState(left->list(0),1,LVIS_SELECTED,LVIS_SELECTED);
    auto drag=[&](HWND target,int x,int y,const wchar_t* expected,bool tab){
        SetActiveWindow(source);NMHDR ev{left->list(0),402,UINT(LVN_BEGINDRAG)};SendMessage(source,WM_NOTIFY,402,(LPARAM)&ev);assert(left->drag);
        assert(left->held.kinds==std::vector<int>{0});
#ifdef VP_TEST_EXPLORER
        if(text(target)==L"VulporynFixtureDrop"){
            SetWindowPos(target,HWND_TOPMOST,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE|SWP_NOACTIVATE);
            POINT hit{x,y};ClientToScreen(target,&hit);assert(WindowFromPoint(hit)==target);
        }
#endif
        POINT pt{x,y};ClientToScreen(target,&pt);ScreenToClient(source,&pt);auto lp=MAKELPARAM(pt.x,pt.y);
        POINT checkpt{x,y};ClientToScreen(target,&checkpt);printf("target %p hit %p root %p main %p dest %p x %d y %d\n",target,WindowFromPoint(checkpt),GetAncestor(WindowFromPoint(checkpt),GA_ROOT),main,destination,x,y);fflush(stdout);SendMessage(source,WM_MOUSEMOVE,MK_LBUTTON,lp);assert(left->tip && IsWindowVisible(left->tip));assert(text(left->tip).find(expected)!=Str::npos);
        if(tab){left->since=GetTickCount64()-600;left->tick();assert(activated);}
        asked=false;SetTimer(nullptr,0,25,decline);SendMessage(source,WM_LBUTTONUP,0,lp);assert(asked && !left->drag && !left->tip && !left->job && !right->job);
    };
    drag(right->list(0),20,15,L"/data/folder",false);drag(main,650,470,L"/data",false);drag(main,660,12,L"/data",true);
#ifdef VP_TEST_EXPLORER
    // Only with a disposable resolver in an isolated build. No system windows.
    // Showing an owned drag tip can reorder the source and its owner. Keep
    // the external target clear of both, as with side-by-side Explorer.
    auto local=CreateWindowExW(WS_EX_TOPMOST|WS_EX_NOACTIVATE,wc.lpszClassName,L"VulporynFixtureDrop",
        WS_POPUP|WS_VISIBLE,160,1,180,47,nullptr,nullptr,GetModuleHandle(nullptr),nullptr);
    assert(local);pump();
    auto oldPath=text(left->c(Local));
    drag(local,40,25,L"Проводник",false);
    assert(text(left->c(Local))==oldPath);
    auto drop=std::make_shared<explorer_target::Target>();
    POINT point{40,25};ClientToScreen(local,&point);assert(explorer_target::resolve(point,*drop));
    Job test;test.src=left->panes[0].server;test.dest=drop->path;test.localDrop=drop;
    test.paths={L"/data/sample"};test.kinds={0};
    test.ticket=std::make_shared<transfers::Item>();test.ticket->ready=true;
    test.run();assert(test.done && test.result==0);
    HANDLE released=CreateFileW(test.dest.c_str(),DELETE,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
        nullptr,OPEN_EXISTING,FILE_FLAG_BACKUP_SEMANTICS,nullptr);
    assert(released!=INVALID_HANDLE_VALUE);CloseHandle(released);
    puts("PASS: reviewed folder pinned during worker, released afterward");
    DestroyWindow(local);
    puts("PASS: external folder hover, decline, no job or sticky local path");
#endif
    assert(files_can_close(main));DestroyWindow(main);CloseHandle(guard);puts("PASS: native list capture, folder hover, terminal, tab activation, decline");
}