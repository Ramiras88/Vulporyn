#ifndef UNICODE
#define UNICODE
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include "files_ui.h"
#include "transfers.h"
#include <commctrl.h>
#include <shobjidl.h>
#include <uxtheme.h>
#include <windowsx.h>
#include <algorithm>
#include <atomic>
#include <memory>
#include <mutex>
#include <thread>

extern "C" int remote_run(const wchar_t* const*,int,const wchar_t* const*,int,
    const wchar_t* const*,int,const wchar_t* const*,int,const wchar_t* const*,int,
    const wchar_t*,void*,bool(*)(void*,unsigned long long,unsigned long long,int,int,const wchar_t*),
    bool(*)(void*,const wchar_t*,unsigned long long,int),wchar_t*,int);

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
    Server src,dst;
    Strings paths;
    Str dest,cwd;
    int side=0,result=2;
    wchar_t error[2048]{};
    std::atomic<bool> stop{false},done{false};
    std::mutex lock;
    std::vector<Row> rows;
    Str progress;
    bool live() const {return src->live() && (!dst || dst->live());}
    bool running() const {return !stop && live();}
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
            if(ticket){
                while(!ticket->ready && running())Sleep(30);
                if(!running()){result=1;done=true;return;}
            }
            auto a=argvOf(src->target.args),e=argvOf(src->target.env),p=argvOf(paths);
            std::vector<const wchar_t*> b,f;
            if(dst){b=argvOf(dst->target.args);f=argvOf(dst->target.env);}
            if(running() && !a.empty() && (!dst || !b.empty()))
                result=remote_run(a.data(),int(a.size()),e.data(),int(e.size()),b.data(),int(b.size()),
                    f.data(),int(f.size()),p.data(),int(p.size()),dest.c_str(),this,report,entry,error,int(_countof(error)));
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
struct Selection { Server src; Strings paths; Str cwd; } copied;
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

struct UI {
    HWND h=nullptr,owner=nullptr;
    UINT dpi=96;
    HFONT font=nullptr,bold=nullptr;
    HBRUSH bg=CreateSolidBrush(panel),edit=CreateSolidBrush(field);
    bool twin=false,drag=false,modal=false,closing=false;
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
        if(worker.joinable()) worker.join();
        DeleteObject(font);DeleteObject(bold);DeleteObject(bg);DeleteObject(edit);
    }
    int px(int n) const {return MulDiv(n,int(dpi),96);}
    HWND c(int id) const {return GetDlgItem(h,id);}
    HWND list(int side) const {return c(side?ListR:List);}
    HWND path(int side) const {return c(side?PathR:Path);}
    void status(const Str& s){SetWindowText(c(Status),s.c_str());}
    void enable(int id,bool on){if(bool(IsWindowEnabled(c(id)))!=on) EnableWindow(c(id),on);}
    void update(){
        bool free=!job && !modal && !drag;
        bool left=free && panes[0].live(),right=free && twin && panes[1].live();
        bool picked=left && ListView_GetSelectedCount(list(0))!=0;
        for(int id:{Path,Up,Home,Refresh,List}) enable(id,left);
        for(int id:{PathR,UpR,HomeR,RefreshR,ListR}) enable(id,right);
        for(int id:{Local,Browse}) enable(id,left);
        enable(Combo,free && servers.size()>1);enable(Expand,free);
        enable(Download,picked);enable(Copy,picked && right && !panes[1].cwd.empty());
        enable(Cancel,job && !job->stop);
    }
    void start(std::shared_ptr<Job> j){
        if(job || modal || !h) return;
        if(!j->live()){status(L"Сеанс SSH завершён");update();return;}
        if(!j->paths.empty()){
            j->ticket=transfers::add(owner,h,false,j->paths.front(),j->src->target.label+L" → "+(j->dst?j->dst->target.label:Str(L"ПК")));
            if(!j->ticket){status(L"Очередь недоступна или заполнена");return;}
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
        if(dest!=L"." && dest.front()!=L'/'){status(L"Введите абсолютный путь, начиная с /");return;}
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
    void stop(){if(job){job->stop=true;status(L"Остановка…");update();}}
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
            if(!job->running()) return;
            if(job->ticket && !job->ticket->ready){status(L"В очереди…");return;}
            Str s;{std::lock_guard<std::mutex> guard(job->lock);s.swap(job->progress);}
            if(!s.empty()) status(s);
            return;
        }
        worker.join();auto j=std::move(job);transfers::finish(j->ticket,j->result);
        if(closing){DestroyWindow(h);return;}
        auto& pane=panes[j->side];
        if(!j->live()) status(L"Сеанс SSH завершён");
        else if(j->result==1 || (j->stop && j->paths.empty())) status(L"Отменено");
        else if(j->result==2 || j->result<0 || j->result>3) status(*j->error?j->error:L"Ошибка SFTP");
        else if(j->result==3) status(L"Частично: "+Str(*j->error?j->error:L"некоторые файлы пропущены"));
        else if(!j->paths.empty()) status(*j->error?j->error:L"Готово · без перезаписи");
        else {
            HWND w=list(j->side);SendMessage(w,WM_SETREDRAW,FALSE,0);ListView_DeleteAllItems(w);
            pane.cwd=std::move(j->cwd);pane.rows=std::move(j->rows);pane.marking=false;
            remember(pane.server,pane.cwd);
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
        if(GetActiveWindow()==h) SetFocus(list(j->side));
    }
    bool pick(){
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
            s.paths.push_back(join(p.cwd,p.rows[i].name));
        }
        return s;
    }
    void stash(int side){
        copied=selection(side);
        status(copied.paths.empty()?L"Выделите файлы или папки":L"В буфере SFTP: "+to_wstring(copied.paths.size())+L" · Ctrl+V в списке назначения");
    }
    void sendTo(Selection sel,Server dst,Str dest){
        if(job || modal || drag || !h)return;
        if(!sel.src || sel.paths.empty()){status(L"Сначала скопируйте файлы в списке SFTP");return;}
        if(!dst || !dst->live() || !sel.src->live()){status(L"Сеанс SSH завершён");return;}
        if(dest.empty() || dest.front()!=L'/'){status(L"Сначала откройте папку назначения");return;}
        if(same(sel.src,dst)){
            for(auto& path:sel.paths)if(dest==sel.cwd || dest==path || dest.find(path+L"/")==0){status(L"Выберите другую папку вне источника");return;}
        }
        Str message=L"Копировать: "+to_wstring(sel.paths.size())+L"\n\nИз: "+sel.src->target.label+L"\n"+sel.paths.front();
        if(sel.paths.size()>1)message+=L"  и ещё "+to_wstring(sel.paths.size()-1);
        message+=L"\n\nВ: "+dst->target.label+L"\n"+dest+L"\n\nПапки объединятся. Существующие файлы будут пропущены.";
        modal=true;int choice=MessageBoxW(h,message.c_str(),L"Копирование SFTP",MB_YESNO|MB_DEFBUTTON2|MB_ICONQUESTION);modal=false;
        if(!h || choice!=IDYES)return;
        if(!sel.src->live() || !dst->live()){status(L"Сеанс SSH завершён · передача отменена");return;}
        auto j=std::make_shared<Job>();j->src=sel.src;j->dst=dst;j->dest=dest;j->paths=std::move(sel.paths);start(j);
    }
    void paste(int side){
        auto& p=panes[side];
        if((side && !twin)||p.cwd!=text(path(side))){status(L"Откройте папку через Enter");return;}
        sendTo(copied,p.server,p.cwd);
    }
    void transfer(bool remote){
        auto& a=panes[0];auto& b=panes[1];
        if(!a.live() || (remote && (!twin || !b.live() || b.cwd.empty()))) return;
        if(text(path(0))!=a.cwd || (remote && text(path(1))!=b.cwd)){
            status(L"Нажмите Enter в строке пути, чтобы открыть папку");return;
        }
        auto j=std::make_shared<Job>();j->src=a.server;
        HWND w=list(0);
        for(int i=ListView_GetNextItem(w,-1,LVNI_SELECTED);i>=0;i=ListView_GetNextItem(w,i,LVNI_SELECTED)){
            if(size_t(i)>=a.rows.size() || a.rows[i].kind>1){status(L"Снимите выделение со ссылок и специальных файлов");return;}
            j->paths.push_back(join(a.cwd,a.rows[i].name));
        }
        if(j->paths.empty()) return;
        if(remote){
            j->dst=b.server;j->dest=b.cwd;
            Str message=L"Скопировать объектов: "+to_wstring(j->paths.size())+L"?\n\nИз: "+a.server->target.label+L"  "+a.cwd+
                L"\nВ: "+b.server->target.label+L"  "+b.cwd+L"\n\nПапки будут объединены. Существующие файлы будут пропущены.";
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
        if(twin){
            MONITORINFO m{};m.cbSize=sizeof(m);GetMonitorInfo(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&m);
            RECT w=m.rcWork;
            int width=std::min<int>(px(850),w.right-w.left),height=std::min<int>(px(530),w.bottom-w.top);
            r.left=std::clamp<LONG>((r.left+r.right-width)/2,w.left,w.right-width);
            r.top=std::clamp<LONG>((r.top+r.bottom-height)/2,w.top,w.bottom-height);
            r.right=r.left+width;r.bottom=r.top+height;
        } else {
            if(!files_area(owner,tab(),&r))return;
            int height=r.bottom-r.top;
            reserved=std::max(0,std::min(height-px(72),std::clamp(height/2,px(210),px(370))));
            if(reserved<px(130))reserved=0;
            r.bottom=r.top+(reserved?reserved:std::max(1,height));
        }
        if(!EqualRect(&r,&old)) SetWindowPos(h,nullptr,r.left,r.top,r.right-r.left,std::max<int>(1,r.bottom-r.top),SWP_NOACTIVATE|SWP_NOZORDER);
    }
    void layout(){
        if(!c(Status)) return;
        RECT r;GetClientRect(h,&r);int w=r.right,b=r.bottom;
        int half=twin?w/2:w,m=px(12),unit=px(31),bottom=b-px(83);
        auto place=[&](int id,int x,int y,int width,int height){MoveWindow(c(id),x,y,std::max(1,width),std::max(1,height),TRUE);};
        for(int id:{PathR,ListR,UpR,RefreshR,Combo,HomeR,Copy}) ShowWindow(c(id),twin?SW_SHOWNA:SW_HIDE);
        if(!twin){
            bool compact=b<px(175);int pad=px(6),u=px(26),foot=b-px(compact?31:59);
            place(Title,pad,pad,w-px(134),u);place(Expand,w-px(126),pad,px(92),u);place(Close,w-u-pad,pad,u,u);
            place(Up,pad,px(34),u,u);place(Home,pad+u,px(34),u,u);place(Refresh,w-pad-u,px(34),u,u);
            place(Path,pad+2*u,px(37),w-2*pad-3*u,px(21));place(List,pad,px(64),w-2*pad,foot-px(67));
            RECT lr;GetClientRect(list(0),&lr);ListView_SetColumnWidth(list(0),0,lr.right);
            place(Download,pad,foot,px(121),u);place(Local,px(133),foot+px(3),w-px(169),px(21));place(Browse,w-pad-u,foot,u,u);
            for(int id:{Download,Local,Browse})ShowWindow(c(id),compact && job?SW_HIDE:SW_SHOWNA);
            ShowWindow(c(Status),compact && !job?SW_HIDE:SW_SHOWNA);
            ShowWindow(c(Cancel),compact && !job?SW_HIDE:SW_SHOWNA);
            place(Status,pad,foot+(compact?0:u),w-px(84),u);place(Cancel,w-px(75),foot+(compact?0:u),px(70),u);
            InvalidateRect(h,nullptr,TRUE);return;
        }
        for(int id:{Download,Local,Browse,Status,Cancel})ShowWindow(c(id),SW_SHOWNA);
        place(Title,m,px(8),half-m-px(twin?106:139),unit);
        place(Expand,half-px(twin?105:140),px(8),px(98),unit);
        place(Close,w-m-unit,px(8),unit,unit);
        place(Combo,half+m,px(11),w-half-2*m-unit-px(6),px(240));
        for(int i=0;i<=(twin?1:0);++i){
            int x=i*half+m,width=half-2*m,y=px(45);
            place(i?UpR:Up,x,y,unit,unit);place(i?HomeR:Home,x+unit,y,unit,unit);
            place(i?PathR:Path,x+unit*2+px(3),y+px(6),width-3*unit-px(6),px(21));
            place(i?RefreshR:Refresh,x+width-unit,y,unit,unit);
            place(i?ListR:List,x,px(84),width,bottom-px(90));
            RECT lr;GetClientRect(list(i),&lr);ListView_SetColumnWidth(list(i),0,lr.right);
        }
        int y=bottom+px(10),x=m;
        if(twin){place(Copy,x,y,px(128),unit);x+=px(136);}
        place(Download,x,y,px(132),unit);x+=px(141);
        place(Local,x,y+px(6),w-m-unit-x-px(4),px(21));place(Browse,w-m-unit,y,unit,unit);
        place(Status,m,y+unit+px(5),w-2*m-px(84),px(28));place(Cancel,w-m-px(78),y+unit+px(4),px(78),px(28));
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
        button(Copy,L"Копировать →");button(Download,L"↓ Скачать на ПК");input(Local,L"Папка на ПК");button(Browse,L"…");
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
            twin=!twin;
            SetWindowLongPtr(h,GWL_STYLE,(GetWindowLongPtr(h,GWL_STYLE)&~WS_THICKFRAME)|(twin?WS_THICKFRAME:0));
            SetWindowPos(h,nullptr,0,0,0,0,SWP_FRAMECHANGED|SWP_NOMOVE|SWP_NOSIZE|SWP_NOZORDER|SWP_NOACTIVATE);
            SetWindowText(c(Expand),twin?L"Одна панель":L"Две панели");
            reserved=0;position();layout();update();PostMessage(owner,WM_APP+79,0,0);if(twin && !panes[1].server) status(servers.size()>1?L"Выберите сервер справа":L"Откройте второй сеанс SSH в терминале");break;
        case Combo:
            if(twin && (event==CBN_SELCHANGE || event==CBN_CLOSEUP) && !SendMessage(c(Combo),CB_GETDROPPEDSTATE,0,0)){
                int k=int(SendMessage(c(Combo),CB_GETCURSEL,0,0))+1;
                if(k<=0 || size_t(k)>=servers.size() || panes[1].server==servers[k]) break;
                panes[1]=Pane{};panes[1].server=servers[k];ListView_DeleteAllItems(list(1));SetWindowText(path(1),L"");
                open(1,L".");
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
                if(count) status(L"Выбрано: "+to_wstring(count)+L" · без перезаписи");
                else status(L"Объектов: "+to_wstring(panes[0].rows.size()));
            }
            if(n->code==LVN_BEGINDRAG){
                held=selection(side);if(held.paths.empty())return;
                fromSide=side;drag=true;hovered=nullptr;GetCursorPos(&mouse);SetCapture(h);status(L"Перетащите на сервер · Esc для отмены");
            }
        }
    }
};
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
        if(tab && !drop && GetTickCount64()-u.since>=500){
            u.since=GetTickCount64();files_hit(u.owner,pt,true);
        }
        if(tab){
            for(auto& s:u.servers)if(s->target.tab==tab && s->live()){dst=s;break;}
            if(!dst){FilesTarget t;if(files_resolve(tab,t)){
                dst=std::make_shared<Session>(t);CloseHandle(t.guard);
                if(dst->live())u.servers.push_back(dst);else dst.reset();
            }}
            if(dst)dest=files_directory(dst->target.guard);
        }
    }
    if(!tab)u.hovered=nullptr;
    if(dst && same(dst,u.held.src) && dest==u.held.cwd)dst.reset();
    if(drop){
        auto selection=u.held;ReleaseCapture();if(u.drag)finishDrag(u);
        if(!dst || !dst->live() || !selection.src || !selection.src->live())return;
        if(dest.empty()){
            copied=selection;files_hit(u.owner,pt,true);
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
    SetCursor(LoadCursor(nullptr,dst?IDC_HAND:IDC_NO));
    if(!dst){if(u.tip)ShowWindow(u.tip,SW_HIDE);return;}
    if(!u.tip){
        u.tip=CreateWindowExW(WS_EX_NOACTIVATE|WS_EX_TOOLWINDOW|WS_EX_TRANSPARENT,L"STATIC",L"",WS_POPUP|SS_CENTERIMAGE|SS_NOPREFIX|SS_PATHELLIPSIS,0,0,1,1,u.h,nullptr,GetModuleHandle(nullptr),nullptr);
        SendMessage(u.tip,WM_SETFONT,(WPARAM)u.font,0);
    }
    auto hint=L"  →  "+dst->target.label+L"   "+(dest.empty()?Str(L"Выбрать папку…"):dest);
    if(text(u.tip)!=hint)SetWindowText(u.tip,hint.c_str());
    MONITORINFO mi{sizeof(mi)};GetMonitorInfo(MonitorFromPoint(pt,MONITOR_DEFAULTTONEAREST),&mi);
    int w=std::min<int>(u.px(530),mi.rcWork.right-mi.rcWork.left);
    SetWindowPos(u.tip,HWND_TOP,std::clamp<LONG>(pt.x+12,mi.rcWork.left,mi.rcWork.right-w),pt.y+u.px(53)>mi.rcWork.bottom?pt.y-u.px(46):pt.y+u.px(17),w,u.px(32),SWP_NOACTIVATE|SWP_SHOWWINDOW);
}
LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    auto u=lookup(h);
    if(msg==WM_NCCREATE){u=panels.back();u->h=h;}
    if(!u) return DefWindowProc(h,msg,wp,lp);
    if(h!=u->h) return DefWindowProc(h,msg,wp,lp);
    switch(msg){
    case WM_TIMER:u->tick();return 0;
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
        int x=r.right/2,y=r.bottom-u->px(u->twin?83:r.bottom<u->px(175)?33:61);
        fill(dc,{0,y,r.right,y+1},line);if(u->twin) fill(dc,{x,1,x+1,y},line);
        SetDCBrushColor(dc,line);FrameRect(dc,&r,(HBRUSH)GetStockObject(DC_BRUSH));EndPaint(h,&ps);return 0;
    }
    case WM_GETMINMAXINFO:
        if(u->twin) ((MINMAXINFO*)lp)->ptMinTrackSize={u->px(640),u->px(300)};
        return 0;
    case WM_NCCALCSIZE:return 0; // client-drawn frame; keep native sizing loop
    case WM_NCHITTEST:
        if(u->twin){
            POINT p{GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};ScreenToClient(h,&p);RECT r;GetClientRect(h,&r);
            int m=u->px(6);bool l=p.x<m,right=p.x>=r.right-m;
            if(p.y<m) return l?HTTOPLEFT:right?HTTOPRIGHT:HTTOP;
            if(p.y>=r.bottom-m) return l?HTBOTTOMLEFT:right?HTBOTTOMRIGHT:HTBOTTOM;
            if(l || right) return l?HTLEFT:HTRIGHT;
            if(p.y<u->px(42)){
                HWND child=ChildWindowFromPointEx(h,p,CWP_SKIPINVISIBLE);
                if(child==h || child==u->c(Title)) return HTCAPTION;
            }
        }break;
    case WM_MOUSEMOVE:
        if(u->drag){u->mouse={GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};ClientToScreen(h,&u->mouse);dragMove(*u,u->mouse,false);}break;
    case WM_LBUTTONUP:
        if(u->drag){POINT pt{GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};ClientToScreen(h,&pt);dragMove(*u,pt,true);}return 0;
    case WM_CAPTURECHANGED:
        if(u->drag)finishDrag(*u);break;
    case WM_CLOSE:
        if(!u->modal){if(u->job){u->closing=true;u->stop();}else DestroyWindow(h);}return 0;
    case WM_NCDESTROY:
        KillTimer(h,1);if(u->drag)finishDrag(*u);u->h=nullptr;
        panels.erase(std::remove(panels.begin(),panels.end(),u),panels.end());PostMessage(u->owner,WM_APP+79,0,0);break;
    }
    return DefWindowProc(h,msg,wp,lp);
}
} // namespace

void files_show(HWND owner,const std::vector<FilesTarget>& targets){
    if(targets.empty()) return;
    auto first=std::make_shared<Session>(targets[0]);
    for(auto u:panels)if(same(first,u->panes[0].server)){
        SetForegroundWindow(u->h);SetFocus(u->list(0));return;
    }
    INITCOMMONCONTROLSEX init{sizeof(init),ICC_LISTVIEW_CLASSES};InitCommonControlsEx(&init);
    WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=proc;wc.lpszClassName=cls;
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);RegisterClass(&wc);
    auto u=std::make_shared<UI>();u->owner=owner;u->dpi=GetDpiForWindow(owner);if(!u->dpi) u->dpi=96;
    for(auto& t:targets) u->servers.push_back(std::make_shared<Session>(t));
    u->panes[0].server=u->servers.front();panels.push_back(u);
    HWND h=CreateWindowEx(WS_EX_TOOLWINDOW|WS_EX_CONTROLPARENT,cls,L"Файлы на сервере",WS_POPUP|WS_CLIPCHILDREN,
        0,0,1,1,owner,nullptr,wc.hInstance,nullptr);
    if(!h){panels.erase(std::remove(panels.begin(),panels.end(),u),panels.end());return;}
    u->build();if(!SetTimer(h,1,80,nullptr)){DestroyWindow(h);return;}
    ShowWindow(h,SW_SHOW);SetForegroundWindow(h);u->open(0,remembered(first));PostMessage(owner,WM_APP+79,0,0);
}

bool files_filter(MSG* m){
    if(!m || m->message!=WM_KEYDOWN)return false;
    auto u=lookup(GetAncestor(m->hwnd,GA_ROOT));
    if(!u || u->modal || (m->hwnd!=u->h && !IsChild(u->h,m->hwnd)) || m->message!=WM_KEYDOWN) return false;
    int id=GetDlgCtrlID(m->hwnd),side=id>=PathR;
    if(id==Combo && SendMessage(m->hwnd,CB_GETDROPPEDSTATE,0,0)) return false;
    if(m->wParam==VK_ESCAPE){if(u->drag) ReleaseCapture();else if(u->job) u->stop();else SendMessage(u->h,WM_CLOSE,0,0);return true;}
    if(m->wParam==VK_TAB){SetFocus(GetNextDlgTabItem(u->h,m->hwnd,GetKeyState(VK_SHIFT)<0));return true;}
    if(u->drag) return true;
    if((id==List || id==ListR) && u->markKey(side,m->wParam)) return true;
    if((id==List || id==ListR) && GetKeyState(VK_CONTROL)<0 && GetKeyState(VK_MENU)>=0 && (m->wParam=='C'||m->wParam=='V')){
        if(!(m->lParam&(1L<<30))){if(m->wParam=='C')u->stash(side);else u->paste(side);}return true;
    }
    if(m->wParam==VK_RETURN){
        if(m->lParam&(1L<<30)) return true;
        if(id==Path || id==PathR) u->open(side,text(m->hwnd));
        else if(id==List || id==ListR) u->enter(side,ListView_GetNextItem(m->hwnd,-1,LVNI_FOCUSED));
        else if(id==Local) u->command(Download,0);
        else if(id==Combo) SendMessage(m->hwnd,CB_SHOWDROPDOWN,TRUE,0);
        else SendMessage(m->hwnd,BM_CLICK,0,0);
        return true;
    }
    if(m->wParam==VK_F5){u->command(side?RefreshR:Refresh,0);return true;}
    if(m->wParam==VK_BACK && (id==List || id==ListR)){u->command(side?UpR:Up,0);return true;}
    if(m->wParam=='A' && GetKeyState(VK_CONTROL)<0){
        if(id==List || id==ListR){ListView_SetItemState(m->hwnd,-1,LVIS_SELECTED,LVIS_SELECTED);}
        else if(id==Path || id==PathR || id==Local) SendMessage(m->hwnd,EM_SETSEL,0,-1);
        else return false;
        return true;
    }
    return false;
}

bool files_can_close(HWND owner){
    auto all=panels;
    for(auto& u:all)if(u->owner==owner && (u->modal || u->job)){ShowWindow(u->h,SW_SHOW);SetForegroundWindow(u->h);return false;}
    for(auto& u:all)if(u->owner==owner && u->h)DestroyWindow(u->h);
    copied={};folders.clear();return true;
}
std::wstring files_directory(HANDLE guard){
    if(!guard || WaitForSingleObject(guard,0)!=WAIT_TIMEOUT)return {};
    auto pid=GetProcessId(guard);
    for(auto& u:panels)for(int i=0;pid && i<=(u->twin?1:0);++i){auto& p=u->panes[i];
        if(p.live() && GetProcessId(p.server->target.guard)==pid)return p.cwd;}
    for(auto& f:folders)if(pid && f.server->live() && GetProcessId(f.server->target.guard)==pid)return f.path;
    return {};
}
void files_sync(HWND owner){
    auto all=panels;
    for(auto& u:all)if(u->owner==owner && u->h && !u->twin){
        RECT r{};bool visible=files_area(owner,u->tab(),&r) && u->panes[0].live();
        if(visible)u->position();else if(u->drag){SetWindowPos(u->h,nullptr,-32000,-32000,0,0,SWP_NOACTIVATE|SWP_NOZORDER|SWP_NOSIZE);continue;}
        if(visible!=bool(IsWindowVisible(u->h)))ShowWindow(u->h,visible?SW_SHOWNA:SW_HIDE);
    }
}
int files_height(const Tab* tab){
    for(auto& u:panels)if(u->tab()==tab && !u->twin && u->panes[0].live() && IsWindowVisible(u->h))return u->reserved;
    return 0;
}