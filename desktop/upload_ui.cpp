#ifndef UNICODE
#define UNICODE
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <dwmapi.h>
#include <algorithm>
#include <condition_variable>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>
#include "manual_child.h"
#include "files_ui.h"
#include "transfers.h"

extern "C" int upload_run(const wchar_t* const*,int,const wchar_t* const*,int,
    const wchar_t* const*,int,const wchar_t*,void*,
    bool(*)(void*,unsigned long long,unsigned long long,int,int,const wchar_t*),
    int(*)(void*,const wchar_t*),wchar_t*,int);

namespace {
using Str=std::wstring;
using U64=unsigned long long;
using Args=const wchar_t* const*;
constexpr auto cls=L"VulporynUpload";
constexpr COLORREF panel=RGB(25,31,46), field=RGB(16,20,33), jade=RGB(92,222,178),
    ink=RGB(224,231,242), muted=RGB(161,176,198), line=RGB(57,69,92),
    active=RGB(32,59,61), red=RGB(255,153,166);
enum Id { Dest=301, Send, Cancel, Endpoint, Sources, Status, Detail, Stats,
          Skip=311, Replace, Both, Apply, ApplyLabel, Notice, Folder };
struct Strings {
    std::vector<Str> store;
    std::vector<const wchar_t*> ptr;
    void copy(Args a,int n){
        for(int i=0;i<n;++i) store.emplace_back(a[i]);
        for(auto& s:store) ptr.push_back(s.c_str());
        ptr.push_back(nullptr);
    }
    int size()const{return int(store.size());}
};
struct Progress { U64 bytes=0,total=0; int done=0,files=0; Str name; };
// The worker never touches an HWND. The UI samples a bounded snapshot and
// answers conflicts in the same window, without a nested terminal message loop.
struct Job {
    transfers::Ticket ticket;
    ManualGuard guard;
    Strings args,env,paths;
    Str dest;
    std::mutex lock;
    std::condition_variable answered;
    Progress progress;
    Str remote;
    bool stop=false,waiting=false,finished=false;
    int choice=0,policy=0,result=2;
    wchar_t error[2048]{};
    static bool report(void* p,U64 bytes,U64 total,int done,int files,const wchar_t* name){
        auto& j=*static_cast<Job*>(p);
        std::lock_guard<std::mutex> guard(j.lock);
        if(j.stop) return false;
        j.ticket->report(bytes,total);
        j.progress={bytes,total,done,files,name?name:L""};
        return true;
    }
    static int ask(void* p,const wchar_t* path){
        auto& j=*static_cast<Job*>(p);
        std::unique_lock<std::mutex> guard(j.lock);
        if(j.stop) return 0;
        if(j.policy) return j.policy;
        j.remote=path?path:L"";
        j.waiting=true;
        j.answered.wait(guard,[&]{return !j.waiting || j.stop;});
        return j.stop?0:j.choice;
    }
    void answer(int value,bool all=false){
        std::lock_guard<std::mutex> guard(lock);
        if(!value) stop=true;
        choice=value;
        if(all) policy=value;
        waiting=false;
        answered.notify_one();
    }
    void run(){
        try {
            while(!ticket->ready){
                {std::lock_guard<std::mutex> g(lock);if(stop){result=1;finished=true;return;}}
                Sleep(30);
            }
            {std::lock_guard<std::mutex> g(lock);
                if(stop || (guard.h && WaitForSingleObject(guard.h,0)!=WAIT_TIMEOUT)){result=1;finished=true;return;}}
            ticket->resume.localSource=true;ticket->resume.source=guard.h;
            continuation::Scope binding(&ticket->resume);
            result=upload_run(args.ptr.data(),args.size(),env.ptr.data(),env.size(),
                paths.ptr.data(),paths.size(),dest.c_str(),this,report,ask,error,2048);
        } catch(...) {result=2;}
        error[2047]=0;
        std::lock_guard<std::mutex> guard(lock);
        finished=true;
    }
};
Str volume(double bytes){
    const wchar_t* units[]={L"Б",L"КиБ",L"МиБ",L"ГиБ",L"ТиБ",L"ПиБ",L"ЭиБ"};
    int i=0;
    while(bytes>=1024 && i<6){bytes/=1024;++i;}
    wchar_t buf[48];
    swprintf_s(buf,L"%.*f %ls",i?1:0,bytes,units[i]);
    return buf;
}
void fill(HDC dc,RECT r,COLORREF color){
    SetDCBrushColor(dc,color);
    FillRect(dc,&r,(HBRUSH)GetStockObject(DC_BRUSH));
}
struct Panel {
    files::Pending pending;
    explicit Panel(const Tab* tab):pending(tab){}
    bool locked()const{return !pending.from || tabInputLocked(pending.from);}
    HWND h{},owner{};
    int dpi=96,bar=0;
    HFONT normal{},heading{};
    HBRUSH bg=CreateSolidBrush(panel),edit=CreateSolidBrush(field);
    Str endpointLabel;
    DWORD pastePid=0;
    std::shared_ptr<Job> job=std::make_shared<Job>();
    std::thread worker;
    U64 started=0;
    bool busy=false,asking=false,cancelling=false,complete=false,failed=false;
    ~Panel(){
        if(worker.joinable()){job->answer(0);worker.detach();} // forced owner destruction
        DeleteObject(normal);DeleteObject(heading);DeleteObject(bg);DeleteObject(edit);
    }
    int px(int n)const{return MulDiv(n,dpi,96);}
    RECT rect(int x,int y,int w,int height)const{return {px(x),px(y),px(x+w),px(y+height)};}
    HWND ctl(int id)const{return GetDlgItem(h,id);}
    void text(int id,const Str& s){SetWindowText(ctl(id),s.c_str());}
    void show(int id,bool on){ShowWindow(ctl(id),on?SW_SHOWNA:SW_HIDE);}
    void focus(int id){if(GetActiveWindow()==h) SetFocus(ctl(id));}
    Str path()const{
        Str s(GetWindowTextLength(ctl(Dest))+1,0);
        s.resize(GetWindowText(ctl(Dest),s.data(),int(s.size())));
        return s;
    }
    static bool valid(const Str& s){
        return !s.empty() && (s.front()==L'/' || s==L"~" || s.rfind(L"~/",0)==0) && s.find(L'\\')==Str::npos &&
            std::none_of(s.begin(),s.end(),[](wchar_t c){return c<32 || c==127;});
    }
    void validate(){
        const bool ok=valid(path());
        EnableWindow(ctl(Send),ok);
        text(Status,ok?L"Проверьте папку назначения":L"Начните путь с / или с ~/ для домашней папки SFTP.");
    }
    bool build(const wchar_t* endpoint){
        normal=CreateFont(-px(13),0,0,0,FW_NORMAL,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");
        heading=CreateFont(-px(14),0,0,0,FW_SEMIBOLD,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");
        bool ok=true;
        auto add=[&](int id,const wchar_t* label,int x,int y,int w,int height,bool visible=true){
            const wchar_t* type=L"STATIC";
            DWORD style=SS_NOPREFIX|SS_CENTERIMAGE|SS_ENDELLIPSIS;
            if(id==Dest){type=L"EDIT";style=WS_TABSTOP|ES_AUTOHSCROLL;}
            if(id==Send || id==Cancel || (id>=Skip && id<=Apply)){
                type=L"BUTTON";style=WS_TABSTOP|(id==Apply?BS_AUTOCHECKBOX:BS_OWNERDRAW);
            }
            if(id==ApplyLabel) style|=SS_NOTIFY;
            if(id==Detail) style=SS_NOPREFIX|SS_CENTERIMAGE|SS_PATHELLIPSIS;
            HWND child=CreateWindowEx(0,type,label,WS_CHILD|style|(visible?WS_VISIBLE:0),
                px(x),px(y),px(w),px(height),h,HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
            if(!child) ok=false;
            SendMessage(child,WM_SETFONT,WPARAM(id==Endpoint?heading:normal),FALSE);
        };
        add(Endpoint,endpoint,14,6,412,22);
        Str summary=L"Выбрано: "+std::to_wstring(job->paths.size())+L"     ";
        for(const auto& item:job->paths.store){
            if(summary.size()>200){summary+=L" …";break;}
            if(&item!=&job->paths.store.front())summary+=L"  ·  ";
            summary+=item.substr(item.find_last_of(L"\\/")+1);
        }
        add(Sources,summary.c_str(),14,28,412,20);
        add(Folder,L"Папка на сервере",14,52,412,18);
        add(Dest,L"",20,77,400,19);
        add(Status,L"",14,104,412,20);
        add(Detail,L"",14,125,412,20);
        add(Stats,L"",14,153,412,20);
        add(Notice,L"Включая вложенные папки и скрытые файлы",14,125,412,20);
        add(Apply,L"",14,175,20,22,false);
        add(ApplyLabel,L"Применить ко всем конфликтам",36,175,390,22,false);
        add(Skip,L"Пропустить",12,202,99,29,false);
        add(Replace,L"Заменить",116,202,87,29,false);
        add(Both,L"Сохранить оба",208,202,119,29,false);
        add(Send,L"Отправить",324,151,102,29);
        add(Cancel,L"Отмена",226,151,91,29);
        SendMessage(ctl(Dest),EM_SETLIMITTEXT,32767,0);
        show(Detail,false);show(Stats,false);validate();
        return ok;
    }
    void conflict(bool on){
        asking=on;
        for(int i=Skip;i<=ApplyLabel;++i) show(i,on);
        show(Notice,false);
        if(on){
            SendMessage(ctl(Apply),BM_SETCHECK,BST_UNCHECKED,0);
            focus(Skip);
            FlashWindow(h,TRUE);
        }else focus(Cancel);
    }
    void start(){
        if(busy || complete) return;
        if(locked()){text(Status,files::readOnly);EnableWindow(ctl(Send),FALSE);return;}
        if(job->guard.h && WaitForSingleObject(job->guard.h,0)!=WAIT_TIMEOUT){
            text(Status,L"SSH-сеанс закрыт. Подключитесь и повторите перенос.");
            EnableWindow(ctl(Send),FALSE);return;
        }
        job->dest=path();
        if(!valid(job->dest)){validate();focus(Dest);return;}
        if(!SetTimer(h,1,100,nullptr)){text(Status,L"Не удалось запустить таймер передачи.");return;}
        job->ticket=transfers::add(owner,h,true,job->paths.store.front(),L"ПК → "+endpointLabel);
        if(!job->ticket){KillTimer(h,1);text(Status,L"Очередь недоступна или заполнена");return;}
        if(locked()){transfers::finish(job->ticket,1);KillTimer(h,1);text(Status,files::readOnly);return;}
        try {worker=std::thread([j=job]{j->run();});}
        catch(...){transfers::finish(job->ticket,2);KillTimer(h,1);text(Status,L"Не удалось запустить передачу.");return;}
        started=GetTickCount64();busy=true;
        SendMessage(ctl(Dest),EM_SETREADONLY,TRUE,0);
        show(Send,false);show(Notice,false);show(Stats,true);show(Detail,true);
        ShowWindow(h,SW_HIDE);
        RECT frame=rect(0,0,440,242);
        AdjustWindowRectExForDpi(&frame,GetWindowLong(h,GWL_STYLE),FALSE,GetWindowLong(h,GWL_EXSTYLE),dpi);
        SetWindowPos(h,nullptr,0,0,frame.right-frame.left,frame.bottom-frame.top,SWP_NOACTIVATE|SWP_NOZORDER|SWP_NOMOVE);
        MoveWindow(ctl(Cancel),px(332),px(202),px(96),px(29),TRUE);
        text(Cancel,L"Отменить");
        text(Status,L"Подготовка к отправке…");text(Notice,L"Передача идёт в фоне. Терминалом можно пользоваться.");
        InvalidateRect(h,nullptr,FALSE);
    }
    void cancel(){
        if(!busy){DestroyWindow(h);return;}
        if(cancelling) return;
        cancelling=true;job->answer(0);
        if(asking) conflict(false);
        EnableWindow(ctl(Cancel),FALSE);
        text(Status,L"Отмена передачи…");text(Notice,L"Дождитесь остановки передачи.");
    }
    void tick(){
        if(!busy || asking) return;
        if(!job->ticket->ready && !cancelling){
            if(job->guard.h && WaitForSingleObject(job->guard.h,0)!=WAIT_TIMEOUT)cancel();
            else text(Status,L"В очереди…");
        }
        Progress p;Str remote;bool done,ask;
        {
            std::lock_guard<std::mutex> guard(job->lock);
            p=job->progress;done=job->finished;ask=job->waiting;
            if(ask) remote=job->remote;
        }
        if(done){
            worker.join();transfers::finish(job->ticket,job->result);KillTimer(h,1);busy=false;complete=true;
            pending.from=nullptr;
            int r=job->result;failed=r==2;
            if(pastePid && (r==0 || r==3) && WaitForSingleObject(job->guard.h,0)==WAIT_TIMEOUT)
                files_refresh_upload(pastePid,job->dest);
            if(!IsWindowVisible(h)){
                if(r==2 || r==3)ShowWindow(h,SW_SHOWNOACTIVATE);
                else {PostMessage(h,WM_CLOSE,0,0);return;}
            }
            text(Status,r==0?L"Передача завершена":r==1?L"Передача отменена":
                r==3?L"Часть файлов пропущена":L"Ошибка передачи");
            text(Detail,job->error);text(Notice,L"");
            text(Cancel,L"Закрыть");EnableWindow(ctl(Cancel),TRUE);focus(Cancel);
        }else if(ask){
            text(Status,L"Файл уже существует. Как поступить?");text(Detail,remote);
            job->ticket->asking=true;ShowWindow(h,SW_SHOWNOACTIVATE);conflict(true);
        }else if(!cancelling && (p.files || p.total || !p.name.empty())){
            text(Status,L"Отправка файлов");text(Detail,p.name);
        }
        double rate=1000.0*double(p.bytes)/double(std::max<U64>(1,GetTickCount64()-started));
        Str eta;
        if(!done && !cancelling && rate>0 && p.total>p.bytes && GetTickCount64()-started>1000){
            auto sec=U64(std::min(359999.0, double(p.total-p.bytes)/rate))+1;
            eta=L"     ≈ "+std::to_wstring(sec/60)+L":"+(sec%60<10?L"0":L"")+std::to_wstring(sec%60);
        }
        text(Stats,volume(double(p.bytes))+L" / "+volume(double(p.total))+L"     "+volume(rate)+
            L"/с     Файлы: "+std::to_wstring(p.done)+L" / "+std::to_wstring(p.files)+eta);
        bar=done && job->result==0?412:p.total?int(412.0*std::min(1.0,double(p.bytes)/double(p.total))):0;
        RECT r=rect(14,147,412,2);InvalidateRect(h,&r,FALSE);
    }
    void command(int id,int event){
        if(id==Dest){
            if(event==EN_CHANGE && !busy && !complete) validate();
            if(event==EN_SETFOCUS || event==EN_KILLFOCUS) InvalidateRect(h,nullptr,FALSE);
        }else if(!event){
            if(id==Cancel) cancel();
            else if(id==Send) start();
            else if(asking && id==ApplyLabel) SendMessage(ctl(Apply),BM_CLICK,0,0);
            else if(asking && id>=Skip && id<=Both){
                bool all=SendMessage(ctl(Apply),BM_GETCHECK,0,0)==BST_CHECKED;
                if(id==Replace){
                    Str message=all?L"Заменить этот и другие совпавшие файлы в этой передаче?":L"Заменить существующий файл?";
                    message+=L"\n\n"+job->remote;
                    if(MessageBoxW(h,message.c_str(),L"Подтвердите замену",MB_YESNO|MB_DEFBUTTON2|MB_ICONWARNING)!=IDYES || cancelling)return;
                }
                if(locked()){cancel();text(Status,files::readOnly);return;}
                job->ticket->asking=false;conflict(false);text(Status,L"Отправка файлов");text(Detail,L"");
                job->answer(id-Skip+1,all);
            }
        }
    }
    void paint(){
        PAINTSTRUCT ps{};HDC dc=BeginPaint(h,&ps);
        fill(dc,ps.rcPaint,panel);
        fill(dc,rect(14,72,412,29),GetFocus()==ctl(Dest)?jade:line);
        fill(dc,rect(15,73,410,27),field);
        if(busy || complete){
            fill(dc,rect(14,147,412,2),line);
            fill(dc,rect(14,147,bar,2),failed?red:jade);
        }
        EndPaint(h,&ps);
    }
    void draw(const DRAWITEMSTRUCT& d){
        auto dc=d.hDC;RECT r=d.rcItem;
        bool disabled=d.itemState&ODS_DISABLED,primary=d.CtlID==Send && !disabled;
        fill(dc,r,panel);SetDCBrushColor(dc,d.itemState&ODS_SELECTED?line:primary?jade:active);
        SetDCPenColor(dc,d.itemState&ODS_FOCUS?ink:primary?jade:line);
        SelectObject(dc,GetStockObject(DC_PEN));SelectObject(dc,GetStockObject(DC_BRUSH));
        RoundRect(dc,0,0,r.right,r.bottom,px(12),px(12));
        SelectObject(dc,normal);SetBkMode(dc,TRANSPARENT);
        SetTextColor(dc,disabled?muted:primary?field:d.CtlID==Replace?red:ink);
        wchar_t label[64];GetWindowText(d.hwndItem,label,64);
        DrawText(dc,label,-1,&r,DT_CENTER|DT_VCENTER|DT_SINGLELINE|DT_NOPREFIX);
    }
};
std::vector<Panel*> reviews;
Panel* lookupUpload(HWND h){for(auto p:reviews)if(p->h==h)return p;return nullptr;}
LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    auto ui=lookupUpload(h);
    if(!ui) return DefWindowProc(h,msg,wp,lp);
    auto& u=*ui;
    switch(msg){
    case WM_ERASEBKGND:return 1;
    case WM_PAINT:u.paint();return 0;
    case WM_DRAWITEM:u.draw(*reinterpret_cast<DRAWITEMSTRUCT*>(lp));return TRUE;
    case WM_CTLCOLOREDIT:case WM_CTLCOLORSTATIC:case WM_CTLCOLORBTN:{
        int id=GetDlgCtrlID(HWND(lp));HDC dc=HDC(wp);
        SetBkColor(dc,id==Dest?field:panel);
        SetTextColor(dc,id==Status?(u.failed?red:jade):id==Endpoint || id==Dest || id==Detail?ink:muted);
        return LRESULT(id==Dest?u.edit:u.bg);
    }
    case WM_TIMER:if(wp==1) u.tick();return 0;
    case continuation::Rebind:{
        if(!u.busy || u.cancelling || !u.job->ticket || u.job->ticket->stop || u.locked())return FALSE;
        auto& control=u.job->ticket->resume;
        if(wp)return control.valid(); // restart must not reconnect
        if(control.phase!=continuation::Interrupted)return FALSE;
        if(control.valid())return TRUE;
        const auto previous=u.pending.from;
        HANDLE live=files_reconnect(u.job->args.store,u.job->env.store,u.pending.from);
        if(!live)return FALSE;
        if(u.locked()){u.pending.from=previous;CloseHandle(live);return FALSE;}
        if(u.job->guard.h)CloseHandle(u.job->guard.h);
        u.job->guard.h=live;control.source=live;
        if(u.pastePid)u.pastePid=GetProcessId(live);
        return TRUE;
    }
    case WM_COMMAND:u.command(LOWORD(wp),HIWORD(wp));return 0;
    case WM_CLOSE:u.cancel();return 0;
    case WM_NCDESTROY:reviews.erase(std::remove(reviews.begin(),reviews.end(),ui),reviews.end());delete &u;break;
    }
    return DefWindowProc(h,msg,wp,lp);
}
} // namespace

static void reviewUpload(const Tab* tab,HWND owner,const wchar_t* endpoint,Args argv,int argc,Args env,int envc,Args paths,int count,HANDLE guard,const Str& hint,DWORD pastePid=0){
    if(!tab || tabInputLocked(tab) || !guard)return;
    files::Pending opening(tab);
    for(auto p:reviews)if(!p->busy && !p->complete){SetForegroundWindow(p->h);MessageBeep(MB_ICONINFORMATION);return;}
    for(auto p:reviews)if(p->busy && !p->asking)ShowWindow(p->h,SW_HIDE);
    if(!endpoint || !argv || argc<1 || envc<0 || (envc && !env) || !paths || count<1) return;
    WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=proc;
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);wc.lpszClassName=cls;
    if(!RegisterClass(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return;
    auto p=std::make_unique<Panel>(tab);p->owner=owner;
    p->pastePid=pastePid;
    if(guard && !DuplicateHandle(GetCurrentProcess(),guard,GetCurrentProcess(),&p->job->guard.h,SYNCHRONIZE,FALSE,0))return;
    p->job->args.copy(argv,argc);p->job->env.copy(env,envc);p->job->paths.copy(paths,count);
    p->dpi=int(GetDpiForWindow(owner));if(!p->dpi) p->dpi=96;
    DWORD style=WS_POPUP|WS_CAPTION|WS_SYSMENU|WS_CLIPCHILDREN;
    RECT r=p->rect(0,0,440,192),o{};GetWindowRect(owner,&o);
    AdjustWindowRectExForDpi(&r,style,FALSE,WS_EX_TOOLWINDOW,p->dpi);
    int w=r.right-r.left,height=r.bottom-r.top;
    MONITORINFO mi{};mi.cbSize=sizeof(mi);
    GetMonitorInfo(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&mi);
    auto a=mi.rcWork;
    int x=std::max(a.left,std::min(a.right-w,(o.left+o.right-w)/2));
    int y=std::max(a.top,std::min(a.bottom-height,(o.top+o.bottom-height)/2));
    HWND h=CreateWindowEx(WS_EX_TOOLWINDOW,cls,L"Отправка по SSH",style,x,y,w,height,owner,nullptr,wc.hInstance,nullptr);
    if(!h) return;
    p->endpointLabel=endpoint;p->h=h;auto ui=p.release();reviews.push_back(ui);
    BOOL dark=TRUE;DwmSetWindowAttribute(h,20,&dark,sizeof(dark));
    DwmSetWindowAttribute(h,35,&panel,sizeof(panel));
    if(!ui->build(endpoint)){DestroyWindow(h);return;}
    if(guard){
        if(!hint.empty() && hint.size()<32768 && Panel::valid(hint)){
            SetDlgItemTextW(h,Folder,hint.front()==L'~'?L"~ — домашняя папка SFTP · проверьте путь":L"Папка назначения · проверьте путь перед отправкой");
            SetDlgItemTextW(h,Dest,hint.c_str());
        }
    }
    ShowWindow(h,SW_SHOW);SetActiveWindow(h);SetFocus(GetDlgItem(h,Dest));
}
extern "C" void upload_show(const Tab* tab,HWND owner,const wchar_t* endpoint,Args argv,int argc,Args env,int envc,Args paths,int count,HANDLE guard,const wchar_t* prompt){
    reviewUpload(tab,owner,endpoint,argv,argc,env,envc,paths,count,guard,files_directory(guard,prompt?prompt:L""));
}
void files_upload(HWND owner,const FilesTarget& target,const std::vector<Str>& paths,const Str& folder){
    // Use this pane's exact folder, even if both panes share the same SSH PID.
    auto pointers=[](const std::vector<Str>& items){
        std::vector<const wchar_t*> result;
        for(const auto& item:items)result.push_back(item.c_str());
        return result;
    };
    auto a=pointers(target.args),e=pointers(target.env),p=pointers(paths);
    reviewUpload(target.tab,owner,target.label.c_str(),a.data(),int(a.size()),e.data(),int(e.size()),
                 p.data(),int(p.size()),target.guard,folder,GetProcessId(target.guard));
}
extern "C" bool upload_filter(MSG* m){
    auto ui=m?lookupUpload(GetAncestor(m->hwnd,GA_ROOT)):nullptr;
    if(!ui || !m || m->message!=WM_KEYDOWN || (m->hwnd!=ui->h && !IsChild(ui->h,m->hwnd))) return false;
    int id=GetDlgCtrlID(m->hwnd);
    switch(m->wParam){
    case VK_ESCAPE:if(!(m->lParam&(1L<<30))) ui->cancel();return true;
    case VK_TAB:SetFocus(GetNextDlgTabItem(ui->h,m->hwnd,GetKeyState(VK_SHIFT)<0));return true;
    case 'A':if(id==Dest && GetKeyState(VK_CONTROL)<0){SendMessage(m->hwnd,EM_SETSEL,0,-1);return true;}return false;
    case VK_RETURN:
        if(m->lParam&(1L<<30)) return true;
        if(id==Dest && !ui->busy && !ui->complete) ui->focus(Send);
        else if(id==Cancel || id==Send || (id>=Skip && id<=Apply)) SendMessage(m->hwnd,BM_CLICK,0,0);
        return true;
    }
    return false;
}
extern "C" bool upload_can_close(HWND owner){
    Panel* ui=nullptr;
    auto all=reviews;
    for(auto p:all)if(p->owner==owner){if(!p->busy)DestroyWindow(p->h);else ui=p;}
    if(!ui)return true;
    ShowWindow(ui->h,SW_SHOW);
    SetForegroundWindow(ui->h);
    const wchar_t* msg=ui->cancelling?L"Дождитесь остановки передачи.":L"Перед закрытием терминала завершите или отмените передачу.";
    ui->text(ui->asking?Stats:Notice,msg);
    MessageBeep(MB_ICONWARNING);return false;
}