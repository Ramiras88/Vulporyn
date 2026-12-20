#ifndef UNICODE
#define UNICODE
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "files_ui.h"
#ifdef VP_PORTABLE
#include "portable.h"
#endif
#include "edit_text.h"
#include "diff_text.h"
#include <richedit.h>
#include <dwmapi.h>
#include "file_paths.h"
#include "explorer_target.h"
#include "transfers.h"
#include <commctrl.h>
#include <shobjidl.h>
#include <uxtheme.h>
#include <windowsx.h>
#include <algorithm>
#include <atomic>
#include <condition_variable>
#include <chrono>
#include <filesystem>
#include <memory>
#include <mutex>
#include <thread>

extern "C" int edit_run(const wchar_t* const*,int,const wchar_t* const*,int,HANDLE,const wchar_t*,int,
    const char*,int,const char*,int,void*,bool(*)(void*),void(*)(void*,const char*,int),wchar_t*,int);
using Resolver=int(*)(void*,const wchar_t*,int,int,unsigned long long,unsigned long long,bool);
extern "C" int remote_checked(const wchar_t* const*,int,const wchar_t* const*,int,
    const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t* const*,int,
    const wchar_t*,void*,bool(*)(void*,unsigned long long,unsigned long long,int,int,const wchar_t*),
    bool(*)(void*,const wchar_t*,unsigned long long,int),wchar_t*,int,bool,Resolver,const int*);

namespace {
using Str=std::wstring;
using Strings=std::vector<Str>;
using U64=unsigned long long;
using std::to_wstring;
constexpr auto cls=L"VulporynFiles";
constexpr COLORREF panel=RGB(25,31,45), field=RGB(16,21,33), jade=RGB(97,222,190),
    ink=RGB(224,233,247), muted=RGB(158,178,204), line=RGB(48,59,80), selected=RGB(37,61,65);
enum Id { Path=401,List,Up,Refresh,Expand,Download,Local,Status,Cancel,Copy,Close,Browse,Home,Title,
          PathR=421,ListR,UpR,RefreshR,Combo,HomeR };
struct Session {
    FilesTarget target;
    bool valid=true;
    explicit Session(const FilesTarget& t):target(t){
        target.guard=nullptr;
        if(t.guard){
            HANDLE self=GetCurrentProcess();
            valid=DuplicateHandle(self,t.guard,self,&target.guard,SYNCHRONIZE|PROCESS_QUERY_LIMITED_INFORMATION,FALSE,0)!=FALSE;
        }
    }
    Session(const Session&)=delete;
    ~Session(){if(target.guard) CloseHandle(target.guard);}
    Str endpoint() const {return target.label.substr(0,target.label.find(L"  ·  ssh "));}
    bool locked() const {return !target.tab || tabInputLocked(target.tab);} // UI thread only
    bool live() const {return valid && (!target.guard || WaitForSingleObject(target.guard,0)==WAIT_TIMEOUT);}
};
using Server=std::shared_ptr<Session>;
struct Row { Str name; U64 size; int kind; };
struct Pane {
    Server server;
    Str cwd;
    std::vector<Row> rows;
    bool marking=false;
    bool live() const {return server && server->live();}
};
Str bytes(U64 n){
    if(n<1024) return to_wstring(n)+L" Б";
    const wchar_t* units[]={L"КБ",L"МБ",L"ГБ",L"ТБ"};
    double f=double(n)/1024; int i=0;
    while(f>=1024 && i<3){f/=1024;++i;}
    wchar_t buf[48]; swprintf_s(buf,f<10?L"%.1f %s":L"%.0f %s",f,units[i]);return buf;
}
std::vector<const wchar_t*> argvOf(const Strings& strings){
    std::vector<const wchar_t*> args;
    for(auto& s:strings) args.push_back(s.c_str());
    return args;
}
// Workers never touch windows. Only the timer consumes results, after joining.
struct Job {
    transfers::Ticket ticket;
    std::shared_ptr<const explorer_target::Target> localDrop;
    Server src,dst;
    Strings paths;
    std::vector<int> kinds;
    Str dest,cwd;
    int side=0,result=2;
    wchar_t error[2048]{};
    std::atomic<bool> stop{false},done{false};
    std::mutex lock;
    std::vector<Row> rows;
    Str progress;
    struct Conflict {
        Str path;
        int incoming,existing;
        U64 from,to;
        bool replace;
    } question{};
    std::condition_variable answered;
    bool waiting=false;
    int answer=0, policy[2][3]{};
    static int resolve(void* ctx,const wchar_t* path,int in,int out,U64 from,U64 to,bool replace) noexcept {
        auto& j=*static_cast<Job*>(ctx);
        if(!path || in<0 || in>1 || out<0 || out>2) return 0;
        try {
            std::unique_lock<std::mutex> guard(j.lock);
            if(!j.running()) return 0;
            int rule=j.policy[in][out];
            if(rule && (rule!=4 || replace)) return rule;
            j.question={path,in,out,from,to,replace};
            j.waiting=true;
            while(j.waiting && j.running()) j.answered.wait_for(guard,std::chrono::milliseconds(80));
            return j.running()?j.answer:0;
        }catch(...){return 0;}
    }
    void decide(int decision,bool all){
        std::lock_guard<std::mutex> guard(lock);
        if(!waiting)return;
        if(all && decision)policy[question.incoming][question.existing]=decision;
        answer=decision;waiting=false;answered.notify_one();
    }
    bool live() const {return src->live() && (!dst || dst->live());}
    bool locked() const {return src->locked() || (dst && dst->locked());}
    // A nested replacement dialog can prevent WM_COMMAND from reaching stop().
    // The hub sets its atomic flag before dispatching that message.
    bool running() const {return !stop && (!ticket || !ticket->stop) && live();}
    static bool report(void* p,U64 n,U64 total,int i,int count,const wchar_t* name) noexcept {
        auto& j=*static_cast<Job*>(p);
        if(!j.running()) return false;
        if(j.paths.empty()) return true;
        try {
            if(j.ticket)j.ticket->report(n,total);
            Str text=bytes(n);
            if(total) text+=L" / "+bytes(total);
            if(count>0) text+=L"   ·   "+to_wstring(i)+L"/"+to_wstring(count);
            if(name && *name) text+=L"   "+Str(name);
            std::lock_guard<std::mutex> guard(j.lock);j.progress=std::move(text);
            return true;
        } catch(...){return false;}
    }
    static bool entry(void* p,const wchar_t* name,U64 size,int kind) noexcept {
        auto& j=*static_cast<Job*>(p);
        if(!j.running() || !name || !*name) return false;
        try {
            std::lock_guard<std::mutex> guard(j.lock);
            if(kind==3){j.cwd=name;return name[0]==L'/';}
            if(wcschr(name,L'/') || !wcscmp(name,L".") || !wcscmp(name,L"..")) return true;
            j.rows.push_back({name,size,kind});return true;
        } catch(...){return false;}
    }
    void run() noexcept {
        try {
            std::unique_ptr<void,decltype(&CloseHandle)> pinned(nullptr,CloseHandle);
            if(ticket){
                while(!ticket->ready && running())Sleep(30);
                if(!running()){result=1;done=true;return;}
                // A queued job may outlive Explorer. Check the directory, not
                // the window, on this worker before opening a transfer channel.
                if(localDrop){
                    if(dest==localDrop->path && explorer_target::same_folder(*localDrop)){
                        HANDLE dir=CreateFileW(dest.c_str(),FILE_LIST_DIRECTORY|FILE_READ_ATTRIBUTES,
                            FILE_SHARE_READ|FILE_SHARE_WRITE,nullptr,OPEN_EXISTING,
                            FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS,nullptr);
                        if(dir!=INVALID_HANDLE_VALUE)pinned.reset(dir);
                    }
                    // Hold without FILE_SHARE_DELETE across SSH startup, prompts
                    // and all files. The local sink guards each child separately.
                    if(!pinned || !explorer_target::same_folder(*localDrop)){
                        wcscpy_s(error,L"Папка на ПК изменилась или недоступна. Выберите её заново.");
                        result=2;done=true;return;
                    }
                }
                ticket->resume.source=src->target.guard;
                ticket->resume.destination=dst?dst->target.guard:nullptr;
            }
            continuation::Scope binding(ticket?&ticket->resume:nullptr);
            auto a=argvOf(src->target.args),e=argvOf(src->target.env),p=argvOf(paths);
            std::vector<const wchar_t*> b,f;
            if(dst){b=argvOf(dst->target.args);f=argvOf(dst->target.env);}
            if(running() && !a.empty() && (!dst || !b.empty()) && kinds.size()==paths.size())
                result=remote_checked(a.data(),int(a.size()),e.data(),int(e.size()),b.data(),int(b.size()),
                    f.data(),int(f.size()),p.data(),int(p.size()),dest.c_str(),this,report,entry,error,int(_countof(error)),
                    dst && src->endpoint()==dst->endpoint(),resolve,kinds.empty()?nullptr:kinds.data());
            if(paths.empty() && !result){
                if(cwd.empty() || cwd.front()!=L'/') result=2;
                std::sort(rows.begin(),rows.end(),[](const Row& x,const Row& y){
                    if((x.kind==1)!=(y.kind==1)) return x.kind==1;
                    return x.name<y.name;
                });
            }
        } catch(...){result=2;}
        done=true;
    }
};
Str text(HWND w){
    Str s(GetWindowTextLength(w)+1,L'\0');s.resize(GetWindowText(w,s.data(),int(s.size())));return s;
}
void fill(HDC dc,RECT r,COLORREF color){
    SetDCBrushColor(dc,color);FillRect(dc,&r,(HBRUSH)GetStockObject(DC_BRUSH));
}
void label(HDC dc,RECT r,const Str& s,COLORREF color,UINT align=DT_LEFT){
    SetBkMode(dc,TRANSPARENT);SetTextColor(dc,color);
    DrawText(dc,s.c_str(),-1,&r,DT_NOPREFIX|DT_SINGLELINE|DT_VCENTER|DT_END_ELLIPSIS|align);
}
struct UI;
using PanelPtr=std::shared_ptr<UI>;
std::vector<PanelPtr> panels;
struct Selection {
    Server src; Strings paths; Str cwd; std::vector<int> kinds;
    void add(Str path,int kind){paths.push_back(std::move(path));kinds.push_back(kind);}
    void moveTo(Job& j){j.src=src;j.paths=std::move(paths);j.kinds=std::move(kinds);}
} copied;
// Copying on a server never replaces the Windows clipboard. Track which
// selection is newer without opening the clipboard on copy or during idle.
DWORD copiedAt=0;
void rememberCopy(Selection s){
    copied=std::move(s);
    copiedAt=GetClipboardSequenceNumber();
}
// Returns false only when the caller should use the internal SFTP selection.
bool pasteLocal(HWND owner,Server dst,Str folder){
    if(!dst || dst->locked())return true; // do not fall back to a previous SFTP selection
    files::Pending pending(dst->target.tab);
    const bool internal=copied.src && !copied.paths.empty();
    if(internal && copiedAt==GetClipboardSequenceNumber())return false;
    if(!IsClipboardFormatAvailable(CF_HDROP))return false;
    if(!OpenClipboard(owner)){
        MessageBoxW(owner,L"Буфер Windows занят. Повторите вставку.",L"Отправка по SSH",MB_ICONINFORMATION);
        return true;
    }
    auto paths=[](){
        struct CloseOnExit { ~CloseOnExit(){CloseClipboard();} } close;
        return files::read(static_cast<HDROP>(GetClipboardData(CF_HDROP)));
    }();
    if(!IsWindow(owner) || !dst->live() || dst->locked())return true;
    if(paths.empty()){
        MessageBoxW(owner,L"Не удалось прочитать список файлов. Скопируйте их в Проводнике ещё раз.",L"Отправка по SSH",MB_ICONINFORMATION);
        return true;
    }
    files_upload(owner,dst->target,paths,folder);
    return true;
}
struct Folder {Server server; Str path;};
std::vector<Folder> folders;
bool same(const Server& a,const Server& b){
    return a && b && a->live() && b->live() && a->target.tab==b->target.tab &&
        GetProcessId(a->target.guard)==GetProcessId(b->target.guard) && a->target.label==b->target.label;
}
void remember(const Server& server,const Str& path){
    folders.erase(std::remove_if(folders.begin(),folders.end(),[](auto& f){return !f.server->live();}),folders.end());
    for(auto& f:folders)if(same(f.server,server)){f.path=path;return;}
    folders.push_back({server,path});
}
Str remembered(const Server& server){for(auto& f:folders)if(same(f.server,server))return f.path;return {};}
PanelPtr lookup(HWND w);
void dragMove(UI& source,POINT pt,bool drop);
void finishDrag(UI& source);
void refreshDestination(const Server& server,const Str& path);

// Conflict dialogs live on the window thread only. One visible card at a time;
// other jobs keep their own cancellable question, never another job's answer.
constexpr auto conflictClass=L"VulporynConflict";
HWND activeCard{};
constexpr int CardSkip=601,CardBoth=602,CardAct=603,CardStop=604,CardAll=605;
LRESULT CALLBACK cardProc(HWND,UINT,WPARAM,LPARAM);
struct UI {
    HWND h=nullptr,owner=nullptr;
    UINT dpi=96;
    HFONT font=nullptr,bold=nullptr;
    HBRUSH bg=CreateSolidBrush(panel),edit=CreateSolidBrush(field);
    bool twin=false,drag=false,modal=false,closing=false;
    bool picker=false,background=false;
    Str literal;
    HWND card{};
    Job::Conflict current{};
    void showQuestion();
    void answerQuestion(int id);
    void dismiss(){
        if(card){auto old=card;card=nullptr;DestroyWindow(old);}
        if(job && job->ticket) job->ticket->asking=false;
    }
    int reserved=0,fromSide=0;
    const Tab* hovered=nullptr;
    ULONGLONG since=0;
    POINT mouse{};
    Selection held;
    HWND tip=nullptr;
    const Tab* tab()const{return servers.front()->target.tab;}
    std::vector<Server> servers;
    Pane panes[2];
    std::shared_ptr<Job> job;
    std::thread worker;
    ~UI(){
        if(job) job->stop=true;
        dismiss();
        if(worker.joinable()) worker.join();
        DeleteObject(font);DeleteObject(bold);DeleteObject(bg);DeleteObject(edit);
    }
    int px(int n) const {return MulDiv(n,int(dpi),96);}
    HWND c(int id) const {return GetDlgItem(h,id);}
    HWND list(int side) const {return c(side?ListR:List);}
    HWND path(int side) const {return c(side?PathR:Path);}
    void status(const Str& s){SetWindowText(c(Status),s.c_str());}
    bool blocked(const Server& endpoint){
        if(endpoint && !endpoint->locked() && !servers.front()->locked())return false;
        status(files::readOnly);return true;
    }
    void enable(int id,bool on){if(bool(IsWindowEnabled(c(id)))!=on) EnableWindow(c(id),on);}
    void update(){
        bool free=!job && !modal && !drag;
        bool left=free && panes[0].live(),right=free && twin && panes[1].live();
        bool picked=left && ListView_GetSelectedCount(list(0))!=0;
        for(int id:{Path,Up,Home,Refresh,List}) enable(id,left);
        for(int id:{PathR,UpR,HomeR,RefreshR,ListR}) enable(id,right);
        const bool writable=left && !panes[0].server->locked();
        for(int id:{Local,Browse}) enable(id,writable);
        enable(Combo,free && servers.size()>1);enable(Expand,free);
        enable(Download,picked && writable);
        enable(Copy,picked && writable && right && !panes[1].server->locked() && !panes[1].cwd.empty());
        enable(Cancel,job && !job->stop);
    }
    void start(std::shared_ptr<Job> j){
        if(job || modal || !h) return;
        if(!j->live()){status(L"Сеанс SSH завершён");update();return;}
        if(!j->paths.empty()){
            if(j->locked()){status(files::readOnly);return;}
            files::Pending pending(j->src->target.tab,j->dst?j->dst->target.tab:nullptr);
            j->ticket=transfers::add(owner,h,false,j->paths.front(),j->src->target.label+L" → "+(j->dst?j->dst->target.label:Str(L"ПК")));
            if(!j->ticket){status(L"Очередь недоступна или заполнена");return;}
            if(j->locked() || !h){transfers::finish(j->ticket,1);return;}
        }
        job=j;status(j->paths.empty()?L"Чтение папки…":L"Подготовка передачи…");
        SetFocus(c(Close));update();layout();
        try {worker=std::thread([j]{j->run();});}
        catch(...){transfers::finish(j->ticket,2);job.reset();status(L"Не удалось запустить операцию");update();layout();}
    }
    void open(int side,Str dest){
        auto& pane=panes[side];
        if(job || !pane.server || (side && !twin)) return;
        if(dest.empty()) dest=L".";
        if(dest!=L"." && dest!=L"~" && dest.rfind(L"~/",0)!=0 && dest.front()!=L'/'){status(L"Введите абсолютный путь, начиная с /");return;}
        auto j=std::make_shared<Job>();j->side=side;j->src=pane.server;j->dest=std::move(dest);start(j);
    }
    void enter(int side,int i){
        auto& p=panes[side];
        if(i<0 || size_t(i)>=p.rows.size()) return;
        auto& row=p.rows[i];
        if(row.kind==1) open(side,join(p.cwd,row.name));
        else if(row.kind!=0) status(L"Ссылки и специальные файлы не поддерживаются");
    }
    static Str join(const Str& cwd,const Str& name){return cwd+(cwd==L"/"?L"":L"/")+name;}
    void stop(){if(job){job->stop=true;dismiss();status(L"Остановка…");update();}}
    void tick(){
        if(drag){dragMove(*this,mouse,false);return;}
        if(!modal && !job && !panes[0].live()){DestroyWindow(h);return;}
        if(modal || drag) return;
        if(!job){
            update();
            if(!panes[0].live()) status(L"Сеанс SSH завершён");
            else if(twin && panes[1].server && !panes[1].live()) status(L"Сеанс назначения завершён");
            return;
        }
        if(!job->done){
            if(!job->running()){dismiss();return;}
            if(card)return;
            if(job->ticket){showQuestion();if(card)return;}
            if(job->ticket && !job->ticket->ready){status(L"В очереди…");return;}
            Str s;{std::lock_guard<std::mutex> guard(job->lock);s.swap(job->progress);}
            if(!s.empty()) status(s);
            return;
        }
        dismiss();worker.join();auto j=std::move(job);transfers::finish(j->ticket,j->result);
        if(closing || background){
            DestroyWindow(h);
            if(j->dst && (j->result==0||j->result==3))refreshDestination(j->dst,j->dest);
            if(background && j->result==2)MessageBoxW(owner,*j->error?j->error:L"Ошибка SFTP",L"Копирование",MB_ICONWARNING);
            return;
        }
        auto& pane=panes[j->side];
        if(!j->live()) status(L"Сеанс SSH завершён");
        else if(j->result==1 || (j->stop && j->paths.empty())) status(L"Отменено");
        else if(j->result==2 || j->result<0 || j->result>3) status(*j->error?j->error:L"Ошибка SFTP");
        else if(j->result==3) status(L"Частично: "+Str(*j->error?j->error:L"некоторые файлы пропущены"));
        else if(!j->paths.empty()) status(*j->error?j->error:L"Готово");
        else {
            HWND w=list(j->side);SendMessage(w,WM_SETREDRAW,FALSE,0);ListView_DeleteAllItems(w);
            pane.cwd=std::move(j->cwd);pane.rows=std::move(j->rows);pane.marking=false;
            if(!picker)remember(pane.server,pane.cwd);
            for(int i=0;i<int(pane.rows.size());++i){
                LVITEM item{};item.mask=LVIF_TEXT;item.iItem=i;item.pszText=pane.rows[i].name.data();
                ListView_InsertItem(w,&item);
            }
            SendMessage(w,WM_SETREDRAW,TRUE,0);
            RECT rr;GetClientRect(w,&rr);ListView_SetColumnWidth(w,0,rr.right);
            InvalidateRect(w,nullptr,TRUE);
            status(pane.rows.empty()?L"Папка пуста":L"Объектов: "+to_wstring(pane.rows.size()));
        }
        SetWindowText(path(j->side),pane.cwd.c_str());update();layout();
        if(j->dst && (j->result==0||j->result==3))refreshDestination(j->dst,j->dest);
        if(picker && j->result==0 && j->paths.empty()){
            status(L"Insert — отметить   ·   Enter — скопировать   ·   Esc — отмена");
            int selectedRow=0;
            for(int i=0;i<int(pane.rows.size());++i)if(pane.rows[i].name==literal){selectedRow=i;break;}
            if(!pane.rows.empty()){
                ListView_SetItemState(list(0),selectedRow,LVIS_FOCUSED,LVIS_FOCUSED);
                ListView_EnsureVisible(list(0),selectedRow,FALSE);
            }
            literal.clear();
        }
        if(GetActiveWindow()==h) SetFocus(list(j->side));
    }
    bool pick(){
        if(!panes[0].live() || panes[0].server->locked()){status(files::readOnly);return false;}
        files::Pending pending(tab());
        IFileOpenDialog* dialog=nullptr;
        if(FAILED(CoCreateInstance(CLSID_FileOpenDialog,nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&dialog)))){
            status(L"Укажите папку вручную");return false;
        }
        modal=true;bool ok=false;
        dialog->SetTitle(L"Куда скачать файлы?");
        if(SUCCEEDED(dialog->SetOptions(FOS_PICKFOLDERS|FOS_FORCEFILESYSTEM|FOS_PATHMUSTEXIST|FOS_NOCHANGEDIR)) && SUCCEEDED(dialog->Show(h))){
            IShellItem* item=nullptr;
            if(SUCCEEDED(dialog->GetResult(&item))){
                PWSTR folder=nullptr;
                if(SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH,&folder))){
                    if(h) ok=SetWindowText(c(Local),folder)!=FALSE;
                    CoTaskMemFree(folder);
                }
                item->Release();
            }
        }
        dialog->Release();modal=false;return ok;
    }
    bool markKey(int side,WPARAM key){
        auto& pane=panes[side];
        if(key!=VK_INSERT && !(pane.marking && (key==VK_UP || key==VK_DOWN))) return false;
        HWND w=list(side);
        if(job || GetFocus()!=w || !IsWindowEnabled(w) || !IsWindowVisible(w) ||
           GetKeyState(VK_CONTROL)<0 || GetKeyState(VK_SHIFT)<0 || GetKeyState(VK_MENU)<0 ||
           GetKeyState(VK_LWIN)<0 || GetKeyState(VK_RWIN)<0) return false;
        int count=ListView_GetItemCount(w);
        if(!count) return true;
        int row=std::max(0,ListView_GetNextItem(w,-1,LVNI_FOCUSED));
        if(key==VK_INSERT){
            UINT state=ListView_GetItemState(w,row,LVIS_SELECTED);
            ListView_SetItemState(w,row,state^LVIS_SELECTED,LVIS_SELECTED);
            // Set after the synchronous selection notification from the list.
            pane.marking=ListView_GetSelectedCount(w)!=0;
        }
        int next=std::clamp(row+(key==VK_UP?-1:1),0,count-1);
        ListView_SetItemState(w,next,LVIS_FOCUSED,LVIS_FOCUSED);
        ListView_SetSelectionMark(w,next);
        ListView_EnsureVisible(w,next,FALSE);
        return true;
    }
    Selection selection(int side){
        Selection s; auto& p=panes[side];
        if(job || modal || !p.live() || p.cwd.empty() || text(path(side))!=p.cwd)return {};
        s.src=p.server;s.cwd=p.cwd;
        for(int i=ListView_GetNextItem(list(side),-1,LVNI_SELECTED);i>=0;i=ListView_GetNextItem(list(side),i,LVNI_SELECTED)){
            if(size_t(i)>=p.rows.size() || p.rows[i].kind>1)return {};
            s.add(join(p.cwd,p.rows[i].name),p.rows[i].kind);
        }
        return s;
    }
    void acceptPick(){
        if(job || drag || modal || !panes[0].live())return;
        if(blocked(panes[0].server)){copied={};return;}
        auto s=selection(0);
        if(!s.src)return;
        if(s.paths.empty() && !ListView_GetSelectedCount(list(0))){
            int i=ListView_GetNextItem(list(0),-1,LVNI_FOCUSED);
            if(i>=0 && size_t(i)<panes[0].rows.size() && panes[0].rows[i].kind<=1)
                s.add(join(s.cwd,panes[0].rows[i].name),panes[0].rows[i].kind);
        }
        if(s.paths.empty()){status(L"Выберите обычные файлы или папки");return;}
        rememberCopy(std::move(s));DestroyWindow(h);SetActiveWindow(owner);SetFocus(owner);
    }
    void stash(int side){
        if(blocked(panes[side].server)){copied={};return;}
        rememberCopy(selection(side));
        status(copied.paths.empty()?L"Выделите файлы или папки":L"В буфере SFTP: "+to_wstring(copied.paths.size())+L" · Ctrl+V в списке назначения");
    }
    void sendTo(Selection sel,Server dst,Str dest){
        if(job || modal || drag || !h)return;
        if(!sel.src || sel.paths.empty()){status(L"Скопируйте файлы в Проводнике или в списке SFTP");return;}
        if(!dst || !dst->live() || !sel.src->live()){status(L"Сеанс SSH завершён");return;}
        if(blocked(sel.src) || blocked(dst))return;
        files::Pending pending(sel.src->target.tab,dst->target.tab);
        if(dest.empty() || (dest.front()!=L'/' && dest!=L"~" && dest.rfind(L"~/",0)!=0)){status(L"Сначала откройте папку назначения");return;}
        if(same(sel.src,dst)){
            for(auto& path:sel.paths)if(dest==path || dest.find(path+L"/")==0){
                MessageBoxW(owner,L"Выберите папку вне исходного каталога.",L"Копирование",MB_ICONINFORMATION);return;
            }
        }
        Str message=L"Копировать: "+to_wstring(sel.paths.size())+L"\n\nИз: "+sel.src->target.label+L"\n"+sel.paths.front();
        if(sel.paths.size()>1)message+=L"  и ещё "+to_wstring(sel.paths.size()-1);
        message+=L"\n\nВ: "+dst->target.label+L"\n"+dest+L"\n\nПри совпадении имён вы сможете выбрать действие.";
        modal=true;int choice=MessageBoxW(background?owner:h,message.c_str(),L"Копирование SFTP",MB_YESNO|MB_DEFBUTTON2|MB_ICONQUESTION);modal=false;
        if(!h || choice!=IDYES)return;
        if(!sel.src->live() || !dst->live()){status(L"Сеанс SSH завершён · передача отменена");return;}
        auto j=std::make_shared<Job>();sel.moveTo(*j);j->dst=dst;j->dest=dest;start(j);
    }
    void paste(int side){
        auto& p=panes[side];
        if(job || modal || drag || !h || (side && !twin) || !p.live())return;
        if(blocked(p.server))return;
        files::Pending pending(tab(),p.server->target.tab);
        if(p.cwd.empty() || p.cwd!=text(path(side))){status(L"Откройте папку через Enter");return;}
        if(!picker && pasteLocal(owner,p.server,p.cwd))return;
        sendTo(copied,p.server,p.cwd);
    }
    void transfer(bool remote){
        auto& a=panes[0];auto& b=panes[1];
        if(!a.live() || (remote && (!twin || !b.live() || b.cwd.empty()))) return;
        if(a.server->locked() || (remote && b.server->locked())){status(files::readOnly);return;}
        files::Pending pending(a.server->target.tab,remote?b.server->target.tab:nullptr);
        if(text(path(0))!=a.cwd || (remote && text(path(1))!=b.cwd)){
            status(L"Нажмите Enter в строке пути, чтобы открыть папку");return;
        }
        auto sel=selection(0);
        if(!sel.src){status(L"Снимите выделение со ссылок и специальных файлов");return;}
        if(sel.paths.empty())return;
        auto j=std::make_shared<Job>();sel.moveTo(*j);
        if(remote){
            j->dst=b.server;j->dest=b.cwd;
            Str message=L"Скопировать объектов: "+to_wstring(j->paths.size())+L"?\n\nИз: "+a.server->target.label+L"  "+a.cwd+
                L"\nВ: "+b.server->target.label+L"  "+b.cwd+L"\n\nПри совпадении имён вы сможете выбрать действие.";
            modal=true;int choice=MessageBox(h,message.c_str(),L"Копирование между серверами",MB_YESNO|MB_DEFBUTTON2|MB_ICONQUESTION);modal=false;
            if(!h || choice!=IDYES) return;
        } else {
            if(text(c(Local)).empty() && !pick()) return;
            j->dest=text(c(Local));
            auto& d=j->dest;
            if(!(d.size()>=3 && ((d[1]==L':' && (d[2]==L'\\' || d[2]==L'/')) || d.compare(0,2,L"\\\\")==0))){
                status(L"Укажите полный путь к папке на ПК");return;
            }
        }
        start(j);
    }
    void position(){
        RECT r{},old{};GetClientRect(owner,&r);MapWindowPoints(owner,nullptr,(POINT*)&r,2);GetWindowRect(h,&old);
        r.top+=px(30);
        if(!files_area(owner,tab(),&r))return;
        int height=r.bottom-r.top;
        reserved=std::max(0,std::min(height-px(72),std::clamp(height/2,px(210),px(370))));
        if(reserved<px(130))reserved=0;
        r.bottom=r.top+(reserved?reserved:std::max(1,height));
        if(!EqualRect(&r,&old)) SetWindowPos(h,nullptr,r.left,r.top,r.right-r.left,std::max<int>(1,r.bottom-r.top),SWP_NOACTIVATE|SWP_NOZORDER);
    }
    void layout(){
        if(!c(Status)) return;
        RECT r;GetClientRect(h,&r);int w=r.right,b=r.bottom;
        int half=twin?w/2:w;
        auto place=[&](int id,int x,int y,int width,int height){MoveWindow(c(id),x,y,std::max(1,width),std::max(1,height),TRUE);};
        for(int id:{PathR,UpR,RefreshR,Combo,HomeR,Copy}) ShowWindow(c(id),twin?SW_SHOWNA:SW_HIDE);
        ShowWindow(list(1),twin && panes[1].server?SW_SHOWNA:SW_HIDE);
        if(!twin){
            ShowWindow(c(Expand),picker?SW_HIDE:SW_SHOWNA);
            bool compact=b<px(175) || picker;int pad=px(6),u=px(26),foot=b-px(compact?31:59);
            place(Title,pad,pad,w-px(134),u);place(Expand,w-px(126),pad,px(92),u);place(Close,w-u-pad,pad,u,u);
            place(Up,pad,px(34),u,u);place(Home,pad+u,px(34),u,u);place(Refresh,w-pad-u,px(34),u,u);
            place(Path,pad+2*u,px(37),w-2*pad-3*u,px(21));place(List,pad,px(64),w-2*pad,foot-px(67));
            RECT lr;GetClientRect(list(0),&lr);ListView_SetColumnWidth(list(0),0,lr.right);
            place(Download,pad,foot,px(121),u);place(Local,px(133),foot+px(3),w-px(169),px(21));place(Browse,w-pad-u,foot,u,u);
            for(int id:{Download,Local,Browse})ShowWindow(c(id),picker || (compact && job)?SW_HIDE:SW_SHOWNA);
            ShowWindow(c(Status),compact && !job && !picker?SW_HIDE:SW_SHOWNA);
            ShowWindow(c(Cancel),compact && !job?SW_HIDE:SW_SHOWNA);
            place(Status,pad,foot+(compact?0:u),w-px(84),u);place(Cancel,w-px(75),foot+(compact?0:u),px(70),u);
            InvalidateRect(h,nullptr,TRUE);return;
        }
        // A single compact footer; no permanent arrows between the lists.
        int pad=px(6),u=px(26),foot=b-px(32);
        place(Title,pad,pad,half-px(108),u);place(Expand,half-px(101),pad,px(95),u);
        place(Combo,half+pad,pad,w-half-3*pad-u,px(240));place(Close,w-pad-u,pad,u,u);
        for(int i=0;i<2;++i){
            int x=i*half+pad,width=half-2*pad;
            place(i?UpR:Up,x,px(34),u,u);
            place(i?HomeR:Home,x+u,px(34),u,u);
            place(i?PathR:Path,x+u*2,px(37),width-3*u,px(21));
            place(i?RefreshR:Refresh,x+width-u,px(34),u,u);
            place(i?ListR:List,x,px(64),width,foot-px(68));
            RECT lr;GetClientRect(list(i),&lr);ListView_SetColumnWidth(list(i),0,lr.right);
        }
        for(int id:{Download,Local,Browse})ShowWindow(c(id),SW_HIDE);
        ShowWindow(c(Status),SW_SHOWNA);ShowWindow(c(Cancel),job?SW_SHOWNA:SW_HIDE);
        place(Copy,pad,foot,px(129),u);place(Status,px(142),foot,w-px(224),u);
        place(Cancel,w-px(76),foot,px(70),u);
        InvalidateRect(h,nullptr,TRUE);
    }
    void build(){
        auto type=[&](int weight){return CreateFont(-px(14),0,0,0,weight,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");};
        font=type(FW_NORMAL);bold=type(FW_SEMIBOLD);
        auto add=[&](int id,LPCWSTR klass,LPCWSTR name,DWORD style){
            HWND child=CreateWindow(klass,name,WS_CHILD|WS_VISIBLE|style,0,0,1,1,h,(HMENU)(INT_PTR)id,GetModuleHandle(nullptr),nullptr);
            SendMessage(child,WM_SETFONT,(WPARAM)(id==Title?bold:font),FALSE);
            return child;
        };
        auto button=[&](int id,LPCWSTR name){add(id,L"BUTTON",name,BS_OWNERDRAW|WS_TABSTOP);};
        auto input=[&](int id,LPCWSTR cue){
            HWND box=add(id,L"EDIT",L"",ES_AUTOHSCROLL|WS_TABSTOP);
            SendMessage(box,EM_SETCUEBANNER,TRUE,(LPARAM)cue);SendMessage(box,EM_SETMARGINS,EC_LEFTMARGIN,px(5));
        };
        add(Title,L"STATIC",servers[0]->target.label.c_str(),SS_CENTERIMAGE|SS_NOPREFIX|SS_ENDELLIPSIS);
        button(Expand,L"Две панели");button(Close,L"×");
        for(int i=0;i<2;++i){
            if(i){
                HWND combo=add(Combo,L"COMBOBOX",L"",CBS_DROPDOWNLIST|WS_TABSTOP|WS_VSCROLL|CBS_OWNERDRAWFIXED|CBS_HASSTRINGS);
                SetWindowTheme(combo,L"DarkMode_CFD",nullptr);
                for(size_t k=1;k<servers.size();++k) SendMessage(combo,CB_ADDSTRING,0,(LPARAM)servers[k]->target.label.c_str());
            }
            button(i?UpR:Up,L"↑");button(i?HomeR:Home,L"⌂");input(i?PathR:Path,L"Путь на сервере");button(i?RefreshR:Refresh,L"↻");
            HWND view=add(i?ListR:List,WC_LISTVIEW,L"",WS_TABSTOP|LVS_REPORT|LVS_NOCOLUMNHEADER|LVS_SHOWSELALWAYS|LVS_OWNERDRAWFIXED);
            SetWindowTheme(view,L"DarkMode_Explorer",nullptr);
            ListView_SetBkColor(view,panel);ListView_SetTextColor(view,ink);ListView_SetTextBkColor(view,panel);
            ListView_SetExtendedListViewStyle(view,LVS_EX_FULLROWSELECT|LVS_EX_DOUBLEBUFFER);
            LVCOLUMN col{};col.mask=LVCF_WIDTH;col.cx=1;ListView_InsertColumn(view,0,&col);
        }
        button(Copy,L"Копировать");button(Download,L"↓ Скачать на ПК");input(Local,L"Папка на ПК");button(Browse,L"…");
        button(Cancel,L"Отмена");add(Status,L"STATIC",L"",SS_CENTERIMAGE|SS_NOPREFIX|SS_ENDELLIPSIS);
        position();layout();update();
    }
    void draw(DRAWITEMSTRUCT& d){
        RECT r=d.rcItem;HDC dc=d.hDC;int id=d.CtlID;
        bool focus=(d.itemState&ODS_FOCUS)!=0,sel=(d.itemState&ODS_SELECTED)!=0;
        int save=SaveDC(dc);SelectObject(dc,font);
        if(id==List || id==ListR){
            auto& p=panes[id==ListR];fill(dc,r,(ListView_GetItemState(d.hwndItem,d.itemID,LVIS_DROPHILITED)&LVIS_DROPHILITED)?RGB(34,86,97):sel?selected:panel);
            if(d.itemID<p.rows.size()){
                auto& row=p.rows[d.itemID];r.left+=px(9);
                label(dc,r,row.kind==1?L"▰":row.kind==0?L"◇":L"↗",row.kind==1?jade:muted);
                r.left+=px(23);r.right-=px(9);
                if(row.kind==0){label(dc,r,bytes(row.size),muted,DT_RIGHT);r.right-=px(82);}
                label(dc,r,row.name,p.live()?ink:muted);
            }
        } else if(id==Combo){
            fill(dc,r,sel?selected:field);r.left+=px(6);
            bool empty=d.itemID==UINT(-1) || size_t(d.itemID)+1>=servers.size();
            label(dc,r,empty?(servers.size()>1?L"Выберите сервер":L"Нет других сеансов"):servers[d.itemID+1]->target.label,jade);
        } else {
            bool primary=id==Copy || (id==Download && !twin),disabled=(d.itemState&ODS_DISABLED)!=0;
            fill(dc,r,disabled?panel:sel?selected:primary?jade:id==Expand || id==Download?line:panel);
            SelectObject(dc,primary?bold:font);
            label(dc,r,text(d.hwndItem),disabled?RGB(112,130,151):primary && !sel?field:ink,DT_CENTER);
        }
        if(focus){RECT f=d.rcItem;InflateRect(&f,-1,-1);DrawFocusRect(dc,&f);}
        RestoreDC(dc,save);
    }
    void command(int id,int event){
        if(modal || drag) return;
        if(id==Close){SendMessage(h,WM_CLOSE,0,0);return;}
        if(id==Cancel){stop();return;}
        if(job || !IsWindowEnabled(c(id))) return;
        int side=id>=PathR;
        switch(id){
        case Expand:
            if(picker)break;
            twin=!twin;
            SetWindowText(c(Expand),twin?L"Одна панель":L"Две панели");
            reserved=0;position();layout();update();PostMessage(owner,WM_APP+79,0,0);if(twin && !panes[1].server) status(servers.size()>1?L"Выберите сервер справа":L"Откройте второй сеанс SSH в терминале");break;
        case Combo:
            if(twin && (event==CBN_SELCHANGE || event==CBN_CLOSEUP) && !SendMessage(c(Combo),CB_GETDROPPEDSTATE,0,0)){
                int k=int(SendMessage(c(Combo),CB_GETCURSEL,0,0))+1;
                if(k<=0 || size_t(k)>=servers.size() || panes[1].server==servers[k]) break;
                auto server=servers[k];
                panes[1]=Pane{};ListView_DeleteAllItems(list(1));SetWindowText(path(1),L"");
                FilesTarget now;
                // Только просмотр папки того же сеанса в правой панели.
                if(!server->live() || !files_resolve(server->target.tab,now,server==servers.front())){
                    status(L"Сеанс назначения завершён");update();break;
                }
                const DWORD pid=GetProcessId(now.guard);
                CloseHandle(now.guard);
                if(!pid || pid!=GetProcessId(server->target.guard) || now.label!=server->target.label || !server->live()){
                    status(L"Сеанс назначения изменился · откройте панели заново");update();break;
                }
                panes[1].server=server;
                open(1,now.hint);
            }break;
        case Up:case UpR:{
            auto d=panes[side].cwd;auto slash=d.find_last_of(L'/');open(side,d.empty()?L".":slash?d.substr(0,slash):L"/");break;
        }
        case Home:case HomeR:open(side,L".");break;
        case Refresh:case RefreshR:open(side,panes[side].cwd);break;
        case Browse:pick();break;
        case Download:case Copy:transfer(id==Copy);break;
        }
    }

    void notify(NMHDR* n){
        if(n->idFrom!=List && n->idFrom!=ListR) return;
        int side=n->idFrom==ListR;
        if(!job && !modal && !drag){
            if(n->code==NM_CLICK) panes[side].marking=false;
            if(n->code==LVN_ITEMCHANGED){
                auto* item=reinterpret_cast<NMLISTVIEW*>(n);
                if((item->uOldState^item->uNewState)&LVIS_SELECTED) panes[side].marking=false;
            }
            if(n->code==NM_DBLCLK) enter(side,((NMITEMACTIVATE*)n)->iItem);
            if(n->code==LVN_ITEMCHANGED && !side && c(Status)){
                update();int count=int(ListView_GetSelectedCount(list(0)));
                if(count) status(L"Выбрано: "+to_wstring(count)+(picker?L" · Enter — скопировать":L" · F4 — правки · F7 — сравнить · Insert — отметить"));
                else status(L"Объектов: "+to_wstring(panes[0].rows.size()));
            }
            if(n->code==LVN_BEGINDRAG){
                if(blocked(panes[side].server))return;
                held=selection(side);if(held.paths.empty())return;
                fromSide=side;drag=true;hovered=nullptr;GetCursorPos(&mouse);SetCapture(h);
                if(GetCapture()!=h){finishDrag(*this);return;}
                status(picker?L"Перетащите на сервер · Esc для отмены":L"В SFTP или Проводник · Esc для отмены");
            }
        }
    }
};
#include "edit_ui.inl"
PanelPtr byCard(HWND h){
    if(h)for(auto& u:panels)if(u->card==h)return u;
    return {};
}
void UI::showQuestion(){
    {
        std::lock_guard<std::mutex> guard(job->lock);
        if(!job->waiting)return;
        job->ticket->asking=true;
        if(activeCard)return;
        current=job->question;
    }
    bool compare=files_compare(), merge=current.incoming==1 && current.existing==1;
    int height=compare?145:105;
    RECT r{};GetClientRect(owner,&r);MapWindowPoints(owner,nullptr,(POINT*)&r,2);
    int x=compare?(r.right+r.left-px(288))/2:r.right-px(296);
    int y=compare?(r.top+r.bottom-px(height))/2:r.bottom-px(height+39);
    MONITORINFO mi{sizeof(mi)};
    if(GetMonitorInfo(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&mi)){
        x=std::max<int>(mi.rcWork.left,std::min<int>(x,mi.rcWork.right-px(288)));
        y=std::max<int>(mi.rcWork.top,std::min<int>(y,mi.rcWork.bottom-px(height)));
    }
    WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=cardProc;
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);wc.lpszClassName=conflictClass;
    RegisterClass(&wc);
    activeCard=card=CreateWindowEx(WS_EX_TOOLWINDOW|WS_EX_CONTROLPARENT,conflictClass,L"Совпадение имён",
        WS_POPUP|WS_CLIPCHILDREN,x,y,px(288),px(height),owner,nullptr,wc.hInstance,nullptr);
    if(!card){stop();return;}
    auto add=[&](int id,int left,int top,int width,int tall,const Str& caption){
        bool button=id<=CardAll;
        DWORD style=button ? WS_TABSTOP|(id==CardAll?BS_AUTOCHECKBOX:BS_OWNERDRAW) :
            SS_CENTERIMAGE|SS_NOPREFIX|(id==607?SS_PATHELLIPSIS:SS_ENDELLIPSIS);
        HWND child=CreateWindow(button?L"BUTTON":L"STATIC",caption.c_str(),WS_CHILD|WS_VISIBLE|style,
           px(left),px(top),px(width),px(tall),card,HMENU(INT_PTR(id)),wc.hInstance,nullptr);
        SendMessage(child,WM_SETFONT,WPARAM(id==607?bold:font),FALSE);
        return child;
    };
    auto& q=current;
    Str target=job->dst?job->dst->target.label:L"ПК";
    add(606,9,3,242,20,(merge?L"Папка · ":q.incoming!=q.existing?L"Разные типы · ":L"Совпадение · ")+target);
    add(607,9,23,270,21,q.path);
    add(CardStop,254,1,29,25,L"×");
    if(compare){
        add(608,9,44,270,20,L"Источник: "+(q.incoming?Str(L"папка"):bytes(q.from)));
        add(609,9,64,270,20,L"Здесь: "+(q.existing?Str(q.existing==1?L"папка":L"другой тип"):bytes(q.to)));
    }
    add(CardAll,9,height-59,271,21,L"Для таких же в этой передаче");
    add(CardSkip,7,height-32,94,26,L"Пропустить");
    add(CardBoth,104,height-32,79,26,L"Оба");
    HWND action=add(CardAct,186,height-32,95,26,merge?L"Объединить":L"Заменить");
    EnableWindow(action,merge || q.replace);
    ShowWindow(card,compare?SW_SHOW:SW_SHOWNOACTIVATE);
    if(compare) SetFocus(GetDlgItem(card,CardSkip));
}
void UI::answerQuestion(int id){
    if(!card || modal || !job)return;
    if(id==CardStop){stop();return;}
    bool all=SendDlgItemMessage(card,CardAll,BM_GETCHECK,0,0)==BST_CHECKED;
    int action=0;
    if(id==CardSkip) action=1;
    else if(id==CardBoth) action=2;
    else if(id==CardAct && current.incoming==1 && current.existing==1) action=3;
    else if(id==CardAct && current.replace){
        auto message=(all?L"Заменить этот и остальные совпавшие обычные файлы в этой передаче?\n\n":
            L"Заменить существующий файл?\n\n")+current.path+L"\n\n"+bytes(current.to)+L" → "+bytes(current.from);
        modal=true;
        int reply=MessageBoxW(card,message.c_str(),L"Подтвердите замену",MB_YESNO|MB_DEFBUTTON2|MB_ICONWARNING);
        modal=false;
        if(reply!=IDYES || !card || !job || !job->running())return;
        action=4;
    }else return;
    if(job->locked()){stop();status(files::readOnly);return;}
    dismiss();job->decide(action,all);
}
LRESULT CALLBACK cardProc(HWND h,UINT m,WPARAM wp,LPARAM lp){
    if(m==WM_NCDESTROY && h==activeCard)activeCard=nullptr;
    auto u=byCard(h);
    if(!u)return DefWindowProc(h,m,wp,lp);
    switch(m){
    case WM_CLOSE:u->answerQuestion(CardStop);return 0;
    case WM_COMMAND:
        if(HIWORD(wp)==BN_CLICKED)u->answerQuestion(LOWORD(wp));
        return 0;
    case WM_ERASEBKGND:return TRUE;
    case WM_PAINT:{
        PAINTSTRUCT ps;auto dc=BeginPaint(h,&ps);RECT r;GetClientRect(h,&r);
        fill(dc,r,panel);SetDCBrushColor(dc,line);FrameRect(dc,&r,(HBRUSH)GetStockObject(DC_BRUSH));
        EndPaint(h,&ps);return 0;
    }
    case WM_CTLCOLORBTN:case WM_CTLCOLORSTATIC:{
        auto dc=HDC(wp);SetBkColor(dc,panel);SetTextColor(dc,GetDlgCtrlID(HWND(lp))==606?jade:ink);
        return LRESULT(u->bg);
    }
    case WM_DRAWITEM:{
        auto& d=*reinterpret_cast<DRAWITEMSTRUCT*>(lp);
        fill(d.hDC,d.rcItem,d.itemState&ODS_SELECTED?selected:d.CtlID==CardStop?panel:line);
        SelectObject(d.hDC,u->font);
        label(d.hDC,d.rcItem,text(d.hwndItem),d.itemState&ODS_DISABLED?muted:d.CtlID==CardAct?jade:ink,DT_CENTER);
        if(d.itemState&ODS_FOCUS)DrawFocusRect(d.hDC,&d.rcItem);
        return TRUE;
    }}
    return DefWindowProc(h,m,wp,lp);
}
PanelPtr lookup(HWND w){
    if(w)for(auto& u:panels)if(u->h==w)return u;
    return {};
}
void refreshDestination(const Server& dst,const Str& path){
    auto all=panels;
    for(auto& u:all)if(!u->job && !u->drag && !u->modal && u->h && IsWindowVisible(u->h)){
        for(int i=0;i<=(u->twin?1:0);++i){auto& p=u->panes[i];
            if(same(p.server,dst) && p.cwd==path && text(u->path(i))==path){u->open(i,path);break;}
        }
    }
}
void finishDrag(UI& u){
    u.drag=false;u.held={};u.hovered=nullptr;
    if(u.tip){DestroyWindow(u.tip);u.tip=nullptr;}
    for(auto& other:panels)if(other->h)for(int i=0;i<=(other->twin?1:0);++i)
        ListView_SetItemState(other->list(i),-1,0,LVIS_DROPHILITED);
    u.status(L"Без перезаписи");PostMessage(u.owner,WM_APP+79,0,0);
}
#include "diff_read.inl"
// Re-resolve the exact SSH process (also for manually typed ssh). Display
// labels and tab indices are not proof that the original route is still live.
bool exportSource(UI& u,int side,const Selection& frozen){
    if(!u.h || u.picker || u.background || u.job || u.modal || u.drag || u.closing ||
       (side && !u.twin) || !frozen.src || frozen.paths.empty() || !frozen.src->live() ||
       u.blocked(frozen.src) || !u.panes[0].live())return false;
    auto current=u.selection(side);
    if(current.src!=frozen.src || current.cwd!=frozen.cwd || current.paths!=frozen.paths ||
       current.kinds!=frozen.kinds)return false;
    return filediff::route(frozen.src);
}
bool reviewable(const Str& s){
    return !s.empty() && s.size()<=1024 && std::none_of(s.begin(),s.end(),[](wchar_t c){
        return c<32 || (c>=127 && c<=159) || (c>=0x2028 && c<=0x202e) || (c>=0x2066 && c<=0x2069);
    });
}
#include "diff_ui.inl"
void exportDrop(UI& u,Selection sel,int side,POINT pt,HWND root){
    if(!sel.src || !u.h)return;
    files::Pending pending(u.tab(),sel.src->target.tab);
    auto stale=[&]{if(u.h)u.status(L"Источник или папка изменились · повторите перенос");};
    if(!exportSource(u,side,sel)){stale();return;}
    // Both shell automation and MessageBox may dispatch window messages.
    struct Review {
        UI& panel;
        explicit Review(UI& p):panel(p){p.modal=true;}
        ~Review(){panel.modal=false;}
    };
    try {
        auto folder=std::make_shared<explorer_target::Target>();
        {
            Review guard(u);
            if(!explorer_target::resolve(pt,*folder) || folder->root!=root || !reviewable(folder->path)){
                if(u.h)u.status(L"Откройте локальную папку в Проводнике или выберите «Скачать на ПК»");
                return;
            }
        }
        if(!exportSource(u,side,sel) || !reviewable(sel.src->target.label) || !reviewable(sel.cwd)){
            stale();return;
        }
        Str message=L"Скопировать на компьютер?  Объектов: "+to_wstring(sel.paths.size())+
            L"\n\nИз: "+sel.src->target.label+L"\n"+sel.cwd+L"\nВ: "+folder->path+L"\n";
        size_t shown=0;
        for(const auto& path:sel.paths){
            auto name=path.substr(path.rfind(L'/')+1);
            if(!reviewable(name)){u.status(L"Имя нельзя показать безопасно · передача отменена");return;}
            if(shown<6 && message.size()+name.size()<1800){message+=L"\n"+name;++shown;}
        }
        if(shown<sel.paths.size())message+=L"\nИ ещё: "+to_wstring(sel.paths.size()-shown);
        message+=L"\n\nОригиналы останутся на сервере.";
        {
            Review guard(u);
            HWND parent=IsWindowVisible(u.h)?u.h:u.owner;
            if(MessageBoxW(parent,message.c_str(),L"Копирование SFTP",MB_YESNO|MB_DEFBUTTON2|MB_ICONQUESTION)!=IDYES){
                if(u.h)u.status(L"Копирование отменено");return;
            }
            if(!u.h || !explorer_target::unchanged(*folder,pt)){stale();return;}
        }
        if(!exportSource(u,side,sel)){stale();return;}
        auto j=std::make_shared<Job>();sel.moveTo(*j);j->side=side;
        j->dest=folder->path;j->localDrop=std::move(folder);u.start(j);
    } catch(...){if(u.h)u.status(L"Не удалось проверить папку Проводника");}
}
void dragMove(UI& u,POINT pt,bool drop){
    if(!u.drag)return;
    Server dst; Str dest;PanelPtr receiver;int side=0,index=-1;
    HWND under=WindowFromPoint(pt);HWND root=GetAncestor(under,GA_ROOT);
    auto over=lookup(root);const Tab* tab=nullptr;
    if(over && over->owner==u.owner){
        side=under==over->list(1);auto& p=over->panes[side];
        if(under==over->list(side) && p.live() && !over->job && !over->modal && p.cwd==text(over->path(side))){
            LVHITTESTINFO hit{};hit.pt=pt;ScreenToClient(under,&hit.pt);index=ListView_HitTest(under,&hit);
            dst=p.server;dest=p.cwd;receiver=over;
            if(index>=0 && size_t(index)<p.rows.size()){
                if(p.rows[index].kind==1)dest=UI::join(dest,p.rows[index].name);
                else {dst.reset();index=-1;}
            }
        }
    }else if(root==u.owner){
        tab=files_hit(u.owner,pt,false);
        if(tab && tab!=u.hovered){u.hovered=tab;u.since=GetTickCount64();}
        if(tab && tabInputLocked(tab))tab=nullptr;
        if(tab && !drop && GetTickCount64()-u.since>=500){
            u.since=GetTickCount64();files_hit(u.owner,pt,true);
        }
        if(tab){
            for(auto& s:u.servers)if(s->target.tab==tab && s->live()){dst=s;break;}
            if(!dst){FilesTarget t;if(files_resolve(tab,t)){
                dst=std::make_shared<Session>(t);CloseHandle(t.guard);
                if(dst->live())u.servers.push_back(dst);else dst.reset();
            }}
            if(dst){
                FilesTarget now;
                if(files_resolve(tab,now)){
                    if(GetProcessId(now.guard)==GetProcessId(dst->target.guard))dest=files_directory(now.guard,now.hint);
                    CloseHandle(now.guard);
                }
                if(dest.empty())dest=files_directory(dst->target.guard);
            }
        }
    }
    if(!tab)u.hovered=dst?dst->target.tab:nullptr;
    if(dst && (dst->locked() || !u.held.src || u.held.src->locked() ||
               (receiver && receiver->servers.front()->locked())))dst.reset();
    if(dst && same(dst,u.held.src) && dest==u.held.cwd)dst.reset();
    const bool external=!over && root && root!=u.owner && !u.picker && !u.background &&
        u.held.src && u.held.src->live() && !u.held.src->locked() && !u.servers.front()->locked() &&
        explorer_target::candidate(pt);
    if(drop){
        if(GetCapture()!=u.h){finishDrag(u);return;}
        auto selection=std::move(u.held);const int sourceSide=u.fromSide;
        ReleaseCapture();if(u.drag)finishDrag(u);
        if(external){exportDrop(u,std::move(selection),sourceSide,pt,root);return;}
        if(!dst || !dst->live() || !selection.src || !selection.src->live())return;
        if(dest.empty()){
            rememberCopy(std::move(selection));files_hit(u.owner,pt,true);
            files_show(u.owner,{dst->target});
            MessageBoxW(u.owner,L"Выберите папку в открывшейся панели и нажмите Ctrl+V в списке файлов. Передача ещё не началась.",L"Куда скопировать?",MB_OK|MB_ICONINFORMATION);return;
        }
        if(!receiver && !IsWindowVisible(u.h)){
            for(auto& v:panels)if(IsWindowVisible(v->h) && same(v->panes[0].server,dst)){receiver=v;break;}
        }
        (receiver?receiver.get():&u)->sendTo(selection,dst,dest);return;
    }
    for(auto& v:panels)if(IsWindowVisible(v->h))for(int i=0;i<=(v->twin?1:0);++i){
        auto w=v->list(i);int want=(receiver==v && side==i && dst)?index:-1;
        int prev=ListView_GetNextItem(w,-1,LVNI_DROPHILITED);
        if(prev!=want){if(prev>=0)ListView_SetItemState(w,prev,0,LVIS_DROPHILITED);
            if(want>=0)ListView_SetItemState(w,want,LVIS_DROPHILITED,LVIS_DROPHILITED);}
    }
    SetCursor(LoadCursor(nullptr,(dst || external)?IDC_HAND:IDC_NO));
    if(!dst && !external){if(u.tip)ShowWindow(u.tip,SW_HIDE);return;}
    if(!u.tip){
        u.tip=CreateWindowExW(WS_EX_NOACTIVATE|WS_EX_TOOLWINDOW|WS_EX_TRANSPARENT,L"STATIC",L"",WS_POPUP|SS_CENTERIMAGE|SS_NOPREFIX|SS_PATHELLIPSIS,0,0,1,1,u.h,nullptr,GetModuleHandle(nullptr),nullptr);
        SendMessage(u.tip,WM_SETFONT,(WPARAM)u.font,0);
    }
    auto hint=external?L"  Проводник · копировать на ПК: "+to_wstring(u.held.paths.size()):
        L"  →  "+dst->target.label+L"   "+(dest.empty()?Str(L"Выбрать папку…"):dest);
    if(text(u.tip)!=hint)SetWindowText(u.tip,hint.c_str());
    MONITORINFO mi{sizeof(mi)};GetMonitorInfo(MonitorFromPoint(pt,MONITOR_DEFAULTTONEAREST),&mi);
    int w=std::min<int>(u.px(external?268:530),mi.rcWork.right-mi.rcWork.left);
    SetWindowPos(u.tip,HWND_TOP,std::clamp<LONG>(pt.x+12,mi.rcWork.left,mi.rcWork.right-w),pt.y+u.px(53)>mi.rcWork.bottom?pt.y-u.px(46):pt.y+u.px(17),w,u.px(32),SWP_NOACTIVATE|SWP_SHOWWINDOW);
}
LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    auto u=lookup(h);
    if(msg==WM_NCCREATE){u=panels.back();u->h=h;}
    if(!u) return DefWindowProc(h,msg,wp,lp);
    if(h!=u->h) return DefWindowProc(h,msg,wp,lp);
    switch(msg){
    case WM_TIMER:u->tick();return 0;
    case continuation::Rebind:
        // Downloads and relays must keep BOTH original sessions, even on restart.
        return u->job && u->job->ticket && u->job->running() && !u->job->locked();
    case WM_CONTEXTMENU:{
        auto view=HWND(wp);int side=view==u->list(1);
        if(!view || view!=u->list(side) || u->picker || u->modal || u->job || u->drag)break;
        POINT pt{GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};
        int i=-1;
        if(lp==-1){
            i=ListView_GetNextItem(view,-1,LVNI_FOCUSED);RECT r{};
            if(i<0 || !ListView_GetItemRect(view,i,&r,LVIR_BOUNDS))return 0;
            pt={r.left+10,r.bottom};ClientToScreen(view,&pt);
        }else{
            LVHITTESTINFO hit{};hit.pt=pt;ScreenToClient(view,&hit.pt);i=ListView_SubItemHitTest(view,&hit);
        }
        auto& pane=u->panes[side];if(i<0 || size_t(i)>=pane.rows.size() || pane.rows[i].kind)return 0;
        if(u->blocked(pane.server))return 0;
        files::Pending pending(u->tab(),pane.server->target.tab);
        auto menu=CreatePopupMenu();if(!menu)return 0;
        AppendMenu(menu,MF_STRING,1,L"Редактировать…\tF4");
        AppendMenu(menu,MF_STRING,2,L"Сравнить с…\tF7");
        u->modal=true;int choice=TrackPopupMenu(menu,TPM_RETURNCMD|TPM_RIGHTBUTTON,pt.x,pt.y,0,h,nullptr);
        DestroyMenu(menu);u->modal=false;
        if(choice==1 && u->h)fileedit::open(*u,side,i);
        if(choice==2 && u->h)filediff::open(*u,side,i);
        return 0;
    }
    case WM_SIZE:u->layout();return 0;
    case WM_MEASUREITEM:((MEASUREITEMSTRUCT*)lp)->itemHeight=u->px(wp==Combo?24:34);return TRUE;
    case WM_DRAWITEM:u->draw(*(DRAWITEMSTRUCT*)lp);return TRUE;
    case WM_COMMAND:
        if(wp==430)u->stash(0);else if(wp==431)u->paste(0);else u->command(LOWORD(wp),HIWORD(wp));return 0;
    case WM_NOTIFY:u->notify((NMHDR*)lp);break;
    case WM_CTLCOLOREDIT:case WM_CTLCOLORLISTBOX:case WM_CTLCOLORSTATIC:{
        HDC dc=(HDC)wp;int id=GetDlgCtrlID((HWND)lp);bool plain=id==Status || id==Title;
        SetTextColor(dc,id==Title?jade:id==Status?muted:ink);SetBkColor(dc,plain?panel:field);
        return (LRESULT)(plain?u->bg:u->edit);
    }
    case WM_ERASEBKGND:return TRUE;
    case WM_PAINT:{
        PAINTSTRUCT ps;HDC dc=BeginPaint(h,&ps);RECT r;GetClientRect(h,&r);fill(dc,r,panel);
        int x=r.right/2,y=r.bottom-u->px(u->twin || u->picker?35:r.bottom<u->px(175)?33:61);
        fill(dc,{0,y,r.right,y+1},line);if(u->twin) fill(dc,{x,1,x+1,y},line);
        SetDCBrushColor(dc,line);FrameRect(dc,&r,(HBRUSH)GetStockObject(DC_BRUSH));EndPaint(h,&ps);return 0;
    }
    case WM_NCCALCSIZE:return 0;
    case WM_MOUSEMOVE:
        if(u->drag){u->mouse={GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};ClientToScreen(h,&u->mouse);dragMove(*u,u->mouse,false);}break;
    case WM_LBUTTONUP:
        if(u->drag){POINT pt{GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};ClientToScreen(h,&pt);dragMove(*u,pt,true);}return 0;
    case WM_CAPTURECHANGED:
        if(u->drag)finishDrag(*u);break;
    case WM_CLOSE:
        if(!u->modal){if(u->job){u->closing=true;u->stop();}else {
            bool restore=GetActiveWindow()==h;DestroyWindow(h);
            if(restore){SetActiveWindow(u->owner);SetFocus(u->owner);}
        }}return 0;
    case WM_NCDESTROY:
        u->dismiss();KillTimer(h,1);if(u->drag)finishDrag(*u);u->h=nullptr;
        panels.erase(std::remove(panels.begin(),panels.end(),u),panels.end());PostMessage(u->owner,WM_APP+79,0,0);break;
    }
    return DefWindowProc(h,msg,wp,lp);
}
} // namespace

void files_refresh_upload(DWORD pid,const Str& folder){
    if(!pid || folder.empty())return;
    for(auto u:panels)if(!u->background && !u->picker && IsWindowVisible(u->h)){
        for(int i=0;i<=(u->twin?1:0);++i){
            auto& p=u->panes[i];
            if(p.live() && GetProcessId(p.server->target.guard)==pid && p.cwd==folder){
                refreshDestination(p.server,folder);
                return;
            }
        }
    }
}
void files_show(HWND owner,const std::vector<FilesTarget>& targets,FileMode mode,const Str& literal){
    if(targets.empty()) return;
    auto first=std::make_shared<Session>(targets[0]);
    if(!first->live())return;
    bool paste=mode==FileMode::Paste;
    Str hint=first->target.hint;
    if(paste){
        if(first->locked()){MessageBoxW(owner,files::readOnly,L"Копирование SFTP",MB_ICONINFORMATION);return;}
        for(auto u:panels)if(!u->background && !u->picker && same(first,u->panes[0].server) && IsWindowVisible(u->h)){
            if(u->job || u->modal || u->drag)MessageBoxW(owner,L"Дождитесь окончания операции в панели назначения.",L"Копирование",MB_ICONINFORMATION);
            else if(u->panes[0].cwd!=text(u->path(0)) || u->panes[0].cwd.empty())
                MessageBoxW(owner,L"Сначала откройте папку через Enter.",L"Копирование",MB_ICONINFORMATION);
            else u->paste(0);
            return;
        }
        hint=files_directory(first->target.guard,hint);
        if(pasteLocal(owner,first,hint))return;
        if(!copied.src || !copied.src->live() || copied.paths.empty()){
            MessageBoxW(owner,L"Скопируйте файлы или папки в Проводнике либо в списке SFTP.",L"Копирование SFTP",MB_ICONINFORMATION);return;
        }
        if(copied.src->locked()){MessageBoxW(owner,files::readOnly,L"Копирование SFTP",MB_ICONINFORMATION);return;}
        if(hint.empty()){
            MessageBoxW(owner,L"Не удалось точно определить папку. Откройте её в списке SFTP и нажмите Ctrl+V.",L"Копирование SFTP",MB_ICONINFORMATION);
            paste=false;mode=FileMode::Browse;
        }
    }
    for(auto u:panels)if(!u->background && same(first,u->panes[0].server)){
        if(filediff::active && filediff::active->origin==u->h){
            auto d=filediff::active;
            if(IsWindowVisible(d->h))SetFocus(d->c(d->viewer?filediff::View:filediff::PathBox));
            return;
        }
        if(paste){
            if(u->job || u->modal || u->drag)MessageBoxW(owner,L"Дождитесь окончания операции в панели назначения.",L"Копирование",MB_ICONINFORMATION);
            else u->sendTo(copied,first,hint);
            return;
        }
        if(!u->job && !u->modal && !u->drag){
            if(mode==FileMode::Dual && !u->twin && !u->picker)u->command(Expand,0);
            if(mode==FileMode::Pick && !u->picker){
                // Do not close an existing browser to turn it into a picker.
                u->status(L"Отметьте файлы и нажмите Ctrl+C");
            }
        }
        SetForegroundWindow(u->h);SetFocus(u->list(0));return;
    }
    INITCOMMONCONTROLSEX init{sizeof(init),ICC_LISTVIEW_CLASSES};InitCommonControlsEx(&init);
    WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=proc;wc.lpszClassName=cls;
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);RegisterClass(&wc);
    auto u=std::make_shared<UI>();u->owner=owner;u->dpi=GetDpiForWindow(owner);if(!u->dpi) u->dpi=96;
    for(auto& t:targets) u->servers.push_back(std::make_shared<Session>(t));
    u->servers.push_back(u->servers.front()); // same connection, independent destination
    u->twin=mode==FileMode::Dual;u->picker=mode==FileMode::Pick;
    u->literal=literal;u->background=paste;
    u->panes[0].server=u->servers.front();panels.push_back(u);
    HWND h=CreateWindowEx(WS_EX_TOOLWINDOW|WS_EX_CONTROLPARENT,cls,L"Файлы на сервере",WS_POPUP|WS_CLIPCHILDREN,
        0,0,1,1,owner,nullptr,wc.hInstance,nullptr);
    if(!h){panels.erase(std::remove(panels.begin(),panels.end(),u),panels.end());return;}
    u->build();if(!SetTimer(h,1,80,nullptr)){DestroyWindow(h);return;}
    if(paste){
        u->sendTo(copied,first,hint);
        if(!u->job && u->h)DestroyWindow(h);
        return;
    }
    if(u->twin)SetWindowText(u->c(Expand),L"Одна панель");
    if(u->picker)SetWindowText(u->c(Title),(L"Быстрый выбор · "+first->target.label).c_str());
    ShowWindow(h,SW_SHOW);SetForegroundWindow(h);
    u->open(0,hint.empty()?remembered(first):hint);PostMessage(owner,WM_APP+79,0,0);
}

bool files_filter(MSG* m){
    if(!m || m->message!=WM_KEYDOWN)return false;
    if(filediff::filter(m) || fileedit::filter(m))return true;
    auto root=GetAncestor(m->hwnd,GA_ROOT);
    if(auto card=byCard(root)){
        if(m->wParam==VK_ESCAPE){card->stop();return true;}
        if(m->wParam==VK_TAB){SetFocus(GetNextDlgTabItem(root,m->hwnd,GetKeyState(VK_SHIFT)<0));return true;}
        if(m->wParam==VK_RETURN){if(!(m->lParam&(1L<<30)))SendMessage(m->hwnd,BM_CLICK,0,0);return true;}
        return false;
    }
    auto u=lookup(root);
    if(!u || u->modal || (m->hwnd!=u->h && !IsChild(u->h,m->hwnd)) || m->message!=WM_KEYDOWN) return false;
    int id=GetDlgCtrlID(m->hwnd),side=id>=PathR;
    if(id==Combo && SendMessage(m->hwnd,CB_GETDROPPEDSTATE,0,0)) return false;
    if(m->wParam==VK_ESCAPE){if(u->drag) ReleaseCapture();else if(u->job) u->stop();else SendMessage(u->h,WM_CLOSE,0,0);return true;}
    if(m->wParam==VK_TAB){SetFocus(GetNextDlgTabItem(u->h,m->hwnd,GetKeyState(VK_SHIFT)<0));return true;}
    if(u->drag) return true;
    if((id==List || id==ListR) && m->wParam==VK_F7 && GetKeyState(VK_CONTROL)>=0 && GetKeyState(VK_SHIFT)>=0){
        if(!(m->lParam&(1L<<30)))filediff::open(*u,side,ListView_GetNextItem(m->hwnd,-1,LVNI_FOCUSED));
        return true;
    }
    if((id==List || id==ListR) && m->wParam==VK_F4 && GetKeyState(VK_CONTROL)>=0 && GetKeyState(VK_SHIFT)>=0){
        if(!(m->lParam&(1L<<30)))fileedit::open(*u,side,ListView_GetNextItem(m->hwnd,-1,LVNI_FOCUSED));
        return true;
    }
    if((id==List || id==ListR) && u->markKey(side,m->wParam)) return true;
    if((id==List || id==ListR) && GetKeyState(VK_CONTROL)<0 && GetKeyState(VK_MENU)>=0 && (m->wParam=='C'||m->wParam=='V')){
        if(!(m->lParam&(1L<<30))){if(m->wParam=='C')u->stash(side);else u->paste(side);}return true;
    }
    if(m->wParam==VK_RETURN){
        if(m->lParam&(1L<<30)) return true;
        if(id==Path || id==PathR) u->open(side,text(m->hwnd));
        else if(id==List && u->picker)u->acceptPick();
        else if(id==List || id==ListR) u->enter(side,ListView_GetNextItem(m->hwnd,-1,LVNI_FOCUSED));
        else if(id==Local) u->command(Download,0);
        else if(id==Combo) SendMessage(m->hwnd,CB_SHOWDROPDOWN,TRUE,0);
        else SendMessage(m->hwnd,BM_CLICK,0,0);
        return true;
    }
    if(m->wParam==VK_F5){u->command(side?RefreshR:Refresh,0);return true;}
    if(m->wParam==VK_BACK && (id==List || id==ListR)){u->command(side?UpR:Up,0);return true;}
    if(m->wParam=='A' && GetKeyState(VK_CONTROL)<0){
        if(id==List || id==ListR){ListView_SetItemState(m->hwnd,-1,GetKeyState(VK_SHIFT)<0?0:LVIS_SELECTED,LVIS_SELECTED);}
        else if(id==Path || id==PathR || id==Local) SendMessage(m->hwnd,EM_SETSEL,0,-1);
        else return false;
        return true;
    }
    return false;
}

namespace {
std::filesystem::path comparePath(){
#ifdef VP_PORTABLE
    if(portable::active())return {};
#endif
    wchar_t buf[32768];auto n=GetEnvironmentVariableW(L"VULPORYN_TEST_DIR",buf,32768);
    bool test=n!=0;
    if(!test)n=GetEnvironmentVariableW(L"LOCALAPPDATA",buf,32768);
    if(!n || n>=32768 || !std::filesystem::path(buf).is_absolute())return {};
    auto root=std::filesystem::path(buf);if(!test)root/=L"Vulporyn";
    return root/L"compare-center";
}
}
static bool portableCenter=false;
bool files_compare(){
#ifdef VP_PORTABLE
    if(portable::active())return portableCenter;
#endif
    auto file=comparePath();if(file.empty())return false;
    HANDLE f=CreateFileW(file.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,
        OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
    if(f==INVALID_HANDLE_VALUE)return false;
    char v[2]{};DWORD n=0;bool result=ReadFile(f,v,2,&n,nullptr) && n==1 && v[0]=='1';
    CloseHandle(f);return result;
}
void files_toggle_compare(HWND owner){
#ifdef VP_PORTABLE
    if(portable::active()){portableCenter=!portableCenter;return;}
#endif
    auto file=comparePath();bool ok=false;
    if(!file.empty()){
        CreateDirectoryW(file.parent_path().c_str(),nullptr);
        auto tmp=file.wstring()+L"."+to_wstring(GetCurrentProcessId())+L".tmp";
        char value=files_compare()?'0':'1';
        HANDLE f=CreateFileW(tmp.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
        if(f!=INVALID_HANDLE_VALUE){
            DWORD n=0;ok=WriteFile(f,&value,1,&n,nullptr) && n==1;CloseHandle(f);
            ok=ok && MoveFileExW(tmp.c_str(),file.c_str(),MOVEFILE_REPLACE_EXISTING|MOVEFILE_WRITE_THROUGH);
            if(!ok)DeleteFileW(tmp.c_str());
        }
    }
    if(!ok)MessageBoxW(owner,L"Не удалось сохранить вид сравнения файлов.",L"Передачи",MB_ICONWARNING);
}
static bool filesBusy(const Tab* tab,bool notify){
    if(!tab)return false;
    if(files::Pending::uses(tab))return true;
    if(auto d=filediff::active;d && d->uses(tab)){
        if(notify)d->close();
        if(filediff::active)return true;
    }
    if(fileedit::active && fileedit::active->server->target.tab==tab)return !notify || fileedit::focus();
    for(auto& u:panels){
        if(u->drag && (u->tab()==tab || u->hovered==tab || (u->held.src && u->held.src->target.tab==tab)))return true;
        if(u->modal && u->tab()==tab)return true;
        auto j=u->job;
        if(j && j->ticket && (j->src->target.tab==tab || (j->dst && j->dst->target.tab==tab))){
            if(notify){if(u->card)SetForegroundWindow(u->card);else transfers::history();}
            return true;
        }
    }
    return false;
}
bool tabLockBusy(const Tab* tab){return filesBusy(tab,false);}
bool files_in_use(const Tab* tab){return filesBusy(tab,true);}
bool files_can_close(HWND owner){
    if(auto d=filediff::active;d && d->owner==owner){d->close();if(filediff::active)return false;}
    if(fileedit::active && fileedit::active->owner==owner){fileedit::focus();return false;}
    auto all=panels;
    for(auto& u:all)if(u->owner==owner && (u->modal || u->job)){
        if(u->card)SetForegroundWindow(u->card);
        else if(!u->background && IsWindowVisible(u->h))SetForegroundWindow(u->h);
        else if(u->job && u->job->ticket && (transfers::folded || !IsWindowVisible(transfers::hub)))
            transfers::history();
        return false;
    }
    for(auto& u:all)if(u->owner==owner && u->h)DestroyWindow(u->h);
    copied={};folders.clear();return true;
}
std::wstring files_directory(HANDLE guard,const Str& hint){
    if(!guard || WaitForSingleObject(guard,0)!=WAIT_TIMEOUT)return {};
    auto pid=GetProcessId(guard);
    for(auto& u:panels)if(!u->background && !u->picker && IsWindowVisible(u->h)){
        for(int i=0;pid && i<=(u->twin?1:0);++i){auto& p=u->panes[i];
            if(p.live() && GetProcessId(p.server->target.guard)==pid && text(u->path(i))==p.cwd)return p.cwd;}
    }
    if(!hint.empty() && (hint.front()==L'/' || hint==L"~" || hint.rfind(L"~/",0)==0))return hint;
    return {};
}
void files_sync(HWND owner){
    filediff::sync(owner);
    auto all=panels;
    for(auto& u:all)if(u->owner==owner && u->h && !u->background){
        if(filediff::active && filediff::active->origin==u->h){ShowWindow(u->h,SW_HIDE);continue;}
        RECT r{};bool visible=files_area(owner,u->tab(),&r) && u->panes[0].live();
        if(visible)u->position();else if(u->drag){SetWindowPos(u->h,nullptr,-32000,-32000,0,0,SWP_NOACTIVATE|SWP_NOZORDER|SWP_NOSIZE);continue;}
        if(visible!=bool(IsWindowVisible(u->h)))ShowWindow(u->h,visible?SW_SHOWNA:SW_HIDE);
        if(visible && !u->modal && !u->drag)u->update();
    }
}
bool files_workspace_panel(const Tab* tab){
    for (auto& u : panels)
        if (u->tab()==tab && !u->background && !u->picker && !u->closing && u->h) return true;
    return false;
}
int files_height(const Tab* tab){
    for(auto& u:panels)if(u->tab()==tab && !u->background && u->panes[0].live() && IsWindowVisible(u->h))return u->reserved;
    return 0;
}
