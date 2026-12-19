// Headless: compile /LD /std:c++17 /utf-8 /EHsc with TEST_FILES, TEST_DROP
// or TEST_UPLOAD. Call check_guards() in the resulting DLL; nullptr = pass.
#define UNICODE
#define NOMINMAX
#include "files_ui.h"
#include <commctrl.h>
#include <shobjidl.h>
#include <atomic>
struct Tab { bool locked=false; } a,b,other;
bool tabInputLocked(const Tab* t){return !t || t->locked;}
#define CHECK(x) do { if(!(x))return #x; } while(0)
static int prompts=0;
static int starts=0,clipboardReads=0;
static bool bothReserved=false;
static Tab *lockOnYes=nullptr;
static int askUser(HWND,LPCWSTR,LPCWSTR,UINT){
    ++prompts;
#ifdef TEST_FILES
    bothReserved=tabLockBusy(&a) && tabLockBusy(&b) && !tabLockBusy(&other);
#endif
    if(lockOnYes)lockOnYes->locked=true;
    return IDYES;
}
#define MessageBoxW askUser
// Never create a window, access the clipboard or talk to SSH, even on RED.
#define CreateWindowExW(...) nullptr
#define RegisterClassW(...) (++starts,0)
#define SetTimer(...) (++starts,0)
#define OpenClipboard(...) FALSE
#define GetClipboardSequenceNumber() 0u
#define IsClipboardFormatAvailable(...) (++clipboardReads,FALSE)
#ifdef TEST_DROP
#include "window_state.h"
static const Tab* sent=nullptr;
static bool reserved=false;
extern "C" bool stopped(Tab*){return false;}
extern "C" bool manual_available(const Tab*){return true;}
extern "C" bool prepare_upload(const Tab* t,HWND,const wchar_t* const*,int){
    sent=t;reserved=files::Pending::uses(t);return true;
}
extern "C" void send_text(Tab* t,const wchar_t*,size_t,bool){sent=t;}
extern "C" __declspec(dllexport) const char* check_guards(){
    tabs.push_back({&a,true,&b});a.locked=true;
    CHECK(!files::target({120,120},false) && !files::target({120,120},true));
    CHECK(files::target({800,120},false)==&b); // manual SSH on unfocused side
    CHECK(!files::start(nullptr,&a,{L"item"}) && !sent);
    CHECK(!files::start(nullptr,&a,{L"item"},true) && !sent);
    lockOnYes=&b;
    CHECK(!files::start(nullptr,&b,{L"item"},true) && !sent);
    b.locked=false;
    CHECK(files::start(nullptr,&b,{L"item"}) && sent==&b && reserved);
    CHECK(!files::Pending::uses(&b));return nullptr;
}
#endif
#ifdef TEST_UPLOAD
#include "upload_ui.cpp"
static int reconnects=0;
static const Tab* focusedTab=&b;
HANDLE files_reconnect(const std::vector<Str>&,std::vector<Str>,const Tab*& bound){
    if(tabInputLocked(focusedTab))return nullptr;
    ++reconnects;bound=focusedTab;return OpenProcess(SYNCHRONIZE,FALSE,GetCurrentProcessId());
}
void files_refresh_upload(DWORD,const Str&){}
Str files_directory(HANDLE,const Str&){return {};}
extern "C" int upload_run(Args,int,Args,int,Args,int,const wchar_t*,void*,
    bool(*)(void*,U64,U64,int,int,const wchar_t*),int(*)(void*,const wchar_t*),wchar_t*,int){return 2;}
extern "C" __declspec(dllexport) const char* check_guards(){
    a.locked=true;
    FilesTarget t{L"A",{L"test"},{},GetCurrentProcess(),&a};
    files_upload(nullptr,t,{L"item"},L"/");CHECK(!starts);
    const wchar_t* item=L"item";
    upload_show(nullptr,nullptr,L"A",&item,1,nullptr,0,&item,1,t.guard,L"/");
    upload_show(&a,nullptr,L"A",&item,1,nullptr,0,&item,1,t.guard,L"/");
    CHECK(!starts); // missing or locked originating tab, fail closed
    upload_show(&b,nullptr,L"B",&item,1,nullptr,0,&item,1,t.guard,L"/");
    CHECK(starts>0);starts=0;
    a.locked=false;files_upload(nullptr,t,{L"item"},L"/");CHECK(starts>0);
    starts=0;
    Panel review(&a);reviews.push_back(&review);
    CHECK(files::Pending::uses(&a) && !files::Pending::uses(&b));
    review.busy=true;review.job->ticket=std::make_shared<transfers::Item>();
    auto& resume=review.job->ticket->resume;
    resume.phase=continuation::Interrupted;
    review.job->guard.h=resume.source=OpenProcess(SYNCHRONIZE,FALSE,GetCurrentProcessId());
    CHECK(resume.source && proc(review.h,continuation::Rebind,0,0));
    a.locked=true;CHECK(!proc(review.h,continuation::Rebind,0,0));
    CHECK(!reconnects && !starts);
    a.locked=false;CloseHandle(resume.source);
    review.job->guard.h=resume.source=CreateEventW(nullptr,TRUE,TRUE,nullptr);
    CHECK(resume.source && !resume.valid());
    b.locked=true;CHECK(!proc(review.h,continuation::Rebind,0,0));
    CHECK(!reconnects && files::Pending::uses(&a));
    b.locked=false;CHECK(proc(review.h,continuation::Rebind,0,0));
    CHECK(reconnects==1 && files::Pending::uses(&b) && !files::Pending::uses(&a));
    resume.phase=continuation::Damaged;CHECK(proc(review.h,continuation::Rebind,1,0));
    b.locked=true;CHECK(!proc(review.h,continuation::Rebind,1,0));
    reviews.clear();
    return nullptr;
}
#endif
#ifdef TEST_FILES
#include "files_ui.cpp"
bool files_area(HWND,const Tab*,RECT*){return false;}
const Tab* files_hit(HWND,POINT,bool){return nullptr;}
bool files_resolve(const Tab*,FilesTarget&,bool){return false;}
void files_upload(HWND,const FilesTarget&,const Strings&,const Str&){}
extern "C" int edit_run(const wchar_t* const*,int,const wchar_t* const*,int,HANDLE,const wchar_t*,int,
    const char*,int,const char*,int,void*,bool(*)(void*),void(*)(void*,const char*,int),wchar_t*,int){return 2;}
extern "C" int remote_checked(const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t* const*,int,
    const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t*,void*,bool(*)(void*,U64,U64,int,int,const wchar_t*),
    bool(*)(void*,const wchar_t*,U64,int),wchar_t*,int,bool,Resolver,const int*){return 2;}
extern "C" __declspec(dllexport) const char* check_guards(){
    auto u=std::make_shared<UI>();panels.push_back(u);
    auto src=std::make_shared<Session>(FilesTarget{L"A",{L"test"},{},nullptr,&a});
    auto dst=std::make_shared<Session>(FilesTarget{L"B",{L"test"},{},GetCurrentProcess(),&b});
    u->servers={src,dst};u->panes[0].server=src;u->panes[1].server=dst;
    auto j=std::make_shared<Job>();j->src=src;u->job=j;
    CHECK(!tabLockBusy(&a)); // directory enumeration is harmless
    j->paths={L"/data"};j->ticket=std::make_shared<transfers::Item>();
    CHECK(tabLockBusy(&a) && !tabLockBusy(&b)); // download
    j->dst=dst;
    CHECK(tabLockBusy(&a) && tabLockBusy(&b) && !tabLockBusy(&other));
    j->ticket->ready=true;j->ticket->resume.phase=continuation::Interrupted;
    CHECK(tabLockBusy(&a) && tabLockBusy(&b));
    u->h=reinterpret_cast<HWND>(-1234);
    CHECK(proc(u->h,continuation::Rebind,0,0));
    b.locked=true;CHECK(!proc(u->h,continuation::Rebind,0,0));b.locked=false;
    a.locked=true;CHECK(!proc(u->h,continuation::Rebind,0,0));a.locked=false;
    u->job.reset();CHECK(!tabLockBusy(&a) && !tabLockBusy(&b));
    fileedit::active=std::make_unique<fileedit::Editor>();fileedit::active->server=dst;
    CHECK(!tabLockBusy(&a) && tabLockBusy(&b));
    auto& editor=*fileedit::active;editor.loaded=true;editor.original="old";
    b.locked=true;editor.begin(1);bool saved=editor.busy || editor.worker.joinable();
    editor.begin(2);bool copiedDraft=editor.busy || editor.worker.joinable();
    fileedit::active.reset();CHECK(!saved && !copiedDraft);
    CHECK(pasteLocal(nullptr,dst,L"/") && !clipboardReads);
    b.locked=false;
    Selection s{src,{L"/data"},L"/",{0}};
    u->held=s;u->drag=true;u->hovered=&b;
    CHECK(tabLockBusy(&a) && tabLockBusy(&b) && !tabLockBusy(&other));
    u->drag=false;u->held={};u->hovered=nullptr;
    a.locked=true;u->sendTo(s,dst,L"/dest");
    CHECK(!prompts && !starts && !u->job);
    a.locked=false;b.locked=true;u->sendTo(s,dst,L"/dest");
    CHECK(!prompts && !starts && !u->job);
    u->start(j);CHECK(!starts); // final gate also covers the two-panel button
    b.locked=false;lockOnYes=&b;u->sendTo(s,dst,L"/dest");
    CHECK(prompts==1 && bothReserved && !starts && !u->job);
    CHECK(!tabLockBusy(&a) && !tabLockBusy(&b));
    b.locked=false;lockOnYes=&a;u->sendTo(s,dst,L"/dest");
    CHECK(prompts==2 && !starts && !u->job);
    j->dst.reset();u->start(j);CHECK(!starts); // locked download
    a.locked=false;lockOnYes=nullptr;u->sendTo(s,dst,L"/dest");
    CHECK(prompts==3 && starts>0); // explicit unlocked request reaches queue
    u->h=nullptr;panels.clear();return nullptr;
}
#endif
