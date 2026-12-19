#ifndef UNICODE
#define UNICODE
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <windowsx.h>
#include <commctrl.h>
#include <commdlg.h>
#include <dwmapi.h>
#include <uxtheme.h>
#include <algorithm>
#include <cwctype>
#include <functional>
#include <memory>
#include <map>
#include <tuple>
#include <set>
#include <utility>
#include <string>
#include <string_view>
#include <vector>
#include "keys.h"
#include "workspaces.h"
#include <wincrypt.h>

extern "C" bool ssh_open(HWND,const wchar_t*,const wchar_t*,int,const wchar_t*,unsigned,bool saved);
extern "C" bool ssh_valid(const wchar_t*,int,const wchar_t*);
bool ssh_wide_editor();

namespace {
using Str = std::wstring;
using Profiles = std::vector<struct Profile>;
constexpr unsigned colors[]={0x5cdeb2,0x85bffa,0xc5a1ff,0xffbf69,0xff879c,0x76dce8};
constexpr auto panel=0x191f2e, field=0x101421, jade=0x5cdeb2, ink=0xe0e7f2,
               muted=0xa1b0c6, line=0x39455c, active=0x203b3d, red=0xff99a6;
constexpr const wchar_t* methods[]={L"Автоматически",L"Пароль",L"SSH-ключ",L"SSH-агент"};
constexpr const wchar_t* titles[]={L"Быстрое подключение",L"Серверы",L"SSH-подключения"};
enum Id { Search=101, Add, Close, List, Connect, Edit, All, Stars, Groups,
          Palette=110, Drawer, Catalog, Preferred, Import=115,
          Name=201, Address, Group, Auth, Key, Browse, Favorite, Save, Cancel, Remove, Retry=211,
          Swatch=220 };
struct Profile {
    Str name,address,group,key;
    int auth=0, color=0;
    bool favorite=false;
    Str consent; // VSH2 only: random opt-in generation followed by spaces::identity.
};
Str text(HWND w){
    Str s(GetWindowTextLength(w)+1,L'\0');
    s.resize(GetWindowText(w,s.data(),int(s.size())));
    auto i=s.find_first_not_of(L" \t\r\n");
    return i==Str::npos ? Str{} : s.substr(i,s.find_last_not_of(L" \t\r\n")-i+1);
}
Str dataPath(LPCWSTR name,bool create=true){
    Str path(32768,0);
    SetLastError(ERROR_SUCCESS);
    DWORD n=GetEnvironmentVariable(L"VULPORYN_TEST_DIR",path.data(),DWORD(path.size()));
    bool test=n || GetLastError()!=ERROR_ENVVAR_NOT_FOUND;
    if(!test) n=GetEnvironmentVariable(L"LOCALAPPDATA",path.data(),DWORD(path.size()));
    if(!n || n>=path.size()) return {};
    path.resize(n);
    if(!test) path+=L"\\Vulporyn";
    if(create && !CreateDirectory(path.c_str(),nullptr) && GetLastError()!=ERROR_ALREADY_EXISTS) return {};
    return path+L"\\"+name;
}
constexpr auto layoutFile=L"ssh-editor-layout";
bool writeLayout(bool wide){
    Str file=dataPath(layoutFile);
    if(file.empty()) return false;
    Str tmp=file+L"."+std::to_wstring(GetCurrentProcessId())+L"."+std::to_wstring(GetTickCount64())+L".tmp";
    HANDLE f=CreateFile(tmp.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
    if(f==INVALID_HANDLE_VALUE) return false;
    std::string_view value=wide?"wide\n":"inline\n";
    DWORD n=0;
    bool ok=WriteFile(f,value.data(),DWORD(value.size()),&n,nullptr) && n==value.size() && FlushFileBuffers(f);
    CloseHandle(f);
    if(ok && MoveFileEx(tmp.c_str(),file.c_str(),MOVEFILE_REPLACE_EXISTING|MOVEFILE_WRITE_THROUGH)) return true;
    DeleteFile(tmp.c_str());
    return false;
}
// Bind each generation to the name + route, not to the row number or address alone.
// A duplicate (even one with retry off) must not revive consent when later deleted.
using Route=std::tuple<std::wstring_view,std::wstring_view,int,std::wstring_view>;
Route route(const Profile& p){return {p.name,p.address,p.auth,p.key};}
// Pass the original only for an untouched checkbox. A fresh opt-in always gets
// a new generation, including off/on within the same unsaved draft.
bool setRetry(Profile& p,bool checked,const Profile* original){
    p.consent.clear();
    if(!checked || p.auth!=2 || p.key.empty()) return true;
    if(original && !original->consent.empty()){
        if(route(*original)==route(p)) p.consent=original->consent;
        return true;
    }
    auto id=spaces::identity(p.name,p.address,p.auth,p.key);
    HCRYPTPROV provider{};
    BYTE random[16]{};
    if(id.empty() || !CryptAcquireContextW(&provider,nullptr,nullptr,PROV_RSA_AES,CRYPT_VERIFYCONTEXT)) return false;
    bool ok=CryptGenRandom(provider,sizeof(random),random)!=FALSE;
    CryptReleaseContext(provider,0);
    if(!ok) return false;
    constexpr auto hex=L"0123456789abcdef";
    for(auto b:random){p.consent+=hex[b>>4];p.consent+=hex[b&15];}
    p.consent+=id;
    return true;
}
bool checkConsents(Profiles& items,bool loading){
    std::map<Route,int> counts;
    std::set<Str> generations;
    for(const auto& p:items){
        for(const auto* s:{&p.name,&p.address,&p.group,&p.key}){
            if(!s->empty() && !WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,s->data(),int(s->size()),
                                                   nullptr,0,nullptr,nullptr)) return false;
        }
        ++counts[route(p)];
    }
    for(auto& p:items){
        if(p.consent.empty()) continue;
        if(p.consent.size()!=96 || p.consent.find_first_not_of(L"0123456789abcdef")!=Str::npos ||
           p.consent.find_first_not_of(L'0')>=32 || !generations.insert(p.consent.substr(0,32)).second) return false;
        const auto& k=p.key;
        if(p.auth!=2 || p.name.empty() || k.size()<4 || k.size()>4096 ||
           !((k[0]>=L'a' && k[0]<=L'z') || (k[0]>=L'A' && k[0]<=L'Z')) || k[1]!=L':' ||
           (k[2]!=L'\\' && k[2]!=L'/') || k.find_first_of(L"\"%$")!=Str::npos ||
           counts[route(p)]!=1 || p.consent.compare(32,64,spaces::identity(p.name,p.address,p.auth,p.key))){
            if(!loading) return false;
            p.consent.clear();
        }
    }
    return true;
}
// UTF-16, version + view, then length-delimited metadata. Never read a key file.
struct Store {
    Str file,snapshot;
    Profiles items;
    int preferred=0;
    bool readable=false;
    bool read(Str& bytes){
        if(file.empty()) return false;
        HANDLE f=CreateFile(file.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,0,nullptr);
        if(f==INVALID_HANDLE_VALUE) return GetLastError()==ERROR_FILE_NOT_FOUND;
        LARGE_INTEGER size{};
        bool ok=GetFileSizeEx(f,&size) && size.QuadPart>=10 && size.QuadPart<=8388608 && !(size.LowPart%2);
        if(ok){
            bytes.resize(size.LowPart/2);
            DWORD n=0;
            ok=ReadFile(f,bytes.data(),size.LowPart,&n,nullptr) && n==size.LowPart;
        }
        CloseHandle(f);
        return ok;
    }
    bool load(bool create=true){
        file=dataPath(L"ssh-profiles.v1",create);
        if(!read(snapshot)) return false;
        if(snapshot.empty()) return true;
        bool v2=snapshot.compare(0,4,L"VSH2")==0;
        if((!v2 && snapshot.compare(0,4,L"VSH1")) || snapshot[4]>2) return false;
        Profiles result;
        for(size_t i=5;i<snapshot.size();){
            if(snapshot.size()-i<7 || result.size()>=4096) return false;
            Profile p;
            p.auth=snapshot[i++]; p.color=snapshot[i++];
            if(p.auth>3 || p.color>=int(std::size(colors)) || snapshot[i]>1) return false;
            p.favorite=snapshot[i++]!=0;
            for(auto s:{&p.name,&p.address,&p.group,&p.key,&p.consent}){
                if(!v2 && s==&p.consent) break;
                if(i==snapshot.size()) return false;
                size_t len=snapshot[i++];
                if(len>snapshot.size()-i || len>32767) return false;
                s->assign(snapshot,i,len); i+=len;
                if(s->find_first_of(L"\r\n\0",0,3)!=Str::npos) return false;
            }
            result.push_back(std::move(p));
        }
        if(v2 && !checkConsents(result,true)) return false;
        preferred=snapshot[4]; items=std::move(result);
        return true;
    }
    bool commit(Profiles next,int view){
        if(!readable || next.size()>4096) return false;
        bool v2=std::any_of(next.begin(),next.end(),[](const auto& p){return !p.consent.empty();});
        if(v2 && !checkConsents(next,false)) return false;
        Str bytes=v2?L"VSH2":L"VSH1";
        bytes+=wchar_t(view);
        for(auto& p:next){
            bytes+=wchar_t(p.auth); bytes+=wchar_t(p.color); bytes+=wchar_t(p.favorite);
            for(auto s:{&p.name,&p.address,&p.group,&p.key,&p.consent}){
                if(!v2 && s==&p.consent) break;
                bytes+=wchar_t(s->size()); bytes+=*s;
            }
        }
        if(bytes.size()>4194304) return false;
        // Serialize writers and reject stale windows instead of losing another instance's changes.
        Str lock=file+L".lock",temp=file+L".tmp";
        HANDLE guard=CreateFile(lock.c_str(),GENERIC_WRITE,0,nullptr,OPEN_ALWAYS,FILE_FLAG_DELETE_ON_CLOSE,nullptr);
        if(guard==INVALID_HANDLE_VALUE) return false;
        Str current;
        bool ok=read(current) && current==snapshot;
        if(ok){
            DeleteFile(temp.c_str());
            HANDLE f=CreateFile(temp.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
            ok=f!=INVALID_HANDLE_VALUE;
            if(ok){
                DWORD n=0,length=DWORD(bytes.size()*2);
                ok=WriteFile(f,bytes.data(),length,&n,nullptr) && n==length && FlushFileBuffers(f);
                CloseHandle(f);
                ok=ok && MoveFileEx(temp.c_str(),file.c_str(),MOVEFILE_REPLACE_EXISTING|MOVEFILE_WRITE_THROUGH);
                if(!ok) DeleteFile(temp.c_str());
            }
        }
        CloseHandle(guard);
        if(ok){items=std::move(next); snapshot=std::move(bytes); preferred=view;}
        return ok;
    }
};
#include "ssh_import.h"

COLORREF rgb(unsigned c){return RGB(c>>16,c>>8,c);}
void box(HDC dc,RECT r,unsigned bg,unsigned edge,int radius=0){
    auto b=SelectObject(dc,GetStockObject(DC_BRUSH)),p=SelectObject(dc,GetStockObject(DC_PEN));
    SetDCBrushColor(dc,rgb(bg)); SetDCPenColor(dc,rgb(edge));
    RoundRect(dc,r.left,r.top,r.right,r.bottom,radius,radius);
    SelectObject(dc,b); SelectObject(dc,p);
}
void label(HDC dc,RECT r,const Str& s,HFONT font,unsigned color=ink,UINT align=DT_LEFT){
    auto prev=SelectObject(dc,font);
    SetBkMode(dc,TRANSPARENT); SetTextColor(dc,rgb(color));
    DrawText(dc,s.c_str(),-1,&r,DT_SINGLELINE|DT_VCENTER|DT_NOPREFIX|DT_END_ELLIPSIS|align);
    SelectObject(dc,prev);
}
// Draw the hint even with classic common controls (no v6 manifest).
LRESULT CALLBACK controlProc(HWND c,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR kind,DWORD_PTR font){
    if(msg==WM_MOUSEMOVE && kind==2){
        TRACKMOUSEEVENT track{sizeof(track),TME_LEAVE,c,0};
        if(!GetProp(c,L"JadeHover")){
            TrackMouseEvent(&track);SetProp(c,L"JadeHover",HANDLE(INT_PTR(1)));InvalidateRect(c,nullptr,FALSE);
        }
    }
    if(msg==WM_MOUSELEAVE && kind==2){RemoveProp(c,L"JadeHover");InvalidateRect(c,nullptr,FALSE);}
    if(kind==2 || (msg!=WM_PAINT && msg!=WM_PRINTCLIENT)) return DefSubclassProc(c,msg,wp,lp);
    if(kind==1){
        PAINTSTRUCT ps{};HDC dc=msg==WM_PAINT?BeginPaint(c,&ps):HDC(wp);
        RECT r;GetClientRect(c,&r);int unit=(r.bottom-r.top)/3;
        box(dc,r,field,GetFocus()==c?jade:line,unit);
        RECT arrow=r;arrow.left=r.right-unit*3;
        label(dc,arrow,L"⌄",HFONT(font),muted,DT_CENTER);
        r.left+=unit;r.right=arrow.left;label(dc,r,text(c),HFONT(font));
        if(msg==WM_PAINT) EndPaint(c,&ps);
        return 0;
    }
    LRESULT result=DefSubclassProc(c,msg,wp,lp);
    if(!GetWindowTextLength(c)){
        HDC dc=msg==WM_PAINT?GetDC(c):HDC(wp);
        RECT r;GetClientRect(c,&r);r.left+=3;
        int id=GetDlgCtrlID(c);
        LPCWSTR hint=id==Search?L"Имя или user@host:port":id==Name?L"Домашний сервер":
                     id==Address?L"user@host:22":id==Group?L"Без группы":L"Путь к файлу";
        label(dc,r,hint,HFONT(font),muted);
        if(msg==WM_PAINT) ReleaseDC(c,dc);
    }
    return result;
}
LRESULT CALLBACK listProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
struct UI {
    HWND h{},owner{};
    HFONT normal{},captionFont{},heading{},symbol{};
    HBRUSH dark{};
    Store db;
    Profile quick;
    std::vector<int> rows;
    std::vector<Str> groups;
    Str error,filter;
    int mode=0,dpi=96,width=0,height=0,split=0,editing=-2,color=0;
    bool favorite=false,building=false,onlyStars=false,withKey=false,wide=false;
    bool importing=false,retryTouched=false;
    void openImport();
    // Logical coordinates shared by field frames, child controls and popup sizing.
    static constexpr int margin=13, column=95, rowHeight=30, pitch=36, firstRow=47;
    static constexpr int retryHeight=23;
    int retryY() const {return firstRow+4*pitch+rowHeight+19;}
    int keyOptionsY() const {return retryY()+retryHeight+3;}
    int optionsY() const {return withKey?keyOptionsY():firstRow+4*pitch+21;}
    int footerY() const {return optionsY()+(wide?38:49);}
    int px(int v) const {return MulDiv(v,dpi,96);}
    RECT rect(int x,int y,int w,int ht) const {return {px(x),px(y),px(x+w),px(y+ht)};}
    HWND ctl(int id) const {return GetDlgItem(h,id);}
    LRESULT send(int id,UINT msg,WPARAM a=0,LPARAM b=0) const {return SendMessage(ctl(id),msg,a,b);}
    int selection() const {return int(send(List,LB_GETCURSEL));}
    int index() const {int n=selection();return n>=0 && n<int(rows.size())?rows[n]:-2;}
    Profile& row(int i){return rows[i]<0?quick:db.items[rows[i]];}
    void fonts(){
        for(auto f:{normal,captionFont,heading,symbol}) if(f) DeleteObject(f);
        auto make=[&](int size,int weight,LPCWSTR face=L"Segoe UI"){
            return CreateFont(-px(size),0,0,0,weight,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,face);
        };
        normal=make(14,400); captionFont=make(12,400); heading=make(16,600); symbol=make(17,400,L"Segoe MDL2 Assets");
    }
    HWND child(int id,LPCWSTR cls,LPCWSTR title,DWORD style,int x,int y,int w,int ht){
        HWND c=CreateWindowEx(0,cls,title,WS_CHILD|WS_VISIBLE|WS_TABSTOP|style,px(x),px(y),px(w),px(ht),h,HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
        SendMessage(c,WM_SETFONT,WPARAM(normal),0);
        if(id!=List) SetWindowSubclass(c,controlProc,!lstrcmp(cls,L"EDIT")?0:!lstrcmp(cls,L"COMBOBOX")?1:2,DWORD_PTR(normal));
        return c;
    }
    void button(int id,LPCWSTR title,int x,int y,int w,int ht=30){
        child(id,L"BUTTON",title,BS_OWNERDRAW|BS_NOTIFY,x,y,w,ht);
    }
    void input(int id,const Str& value,int x,int y,int w,int limit){
        child(id,L"EDIT",value.c_str(),ES_AUTOHSCROLL,x,y,w,20);
        send(id,EM_SETLIMITTEXT,limit);
    }
    void combo(int id,int x,int y,int w){
        HWND c=child(id,L"COMBOBOX",L"",CBS_DROPDOWNLIST|CBS_HASSTRINGS|CBS_OWNERDRAWFIXED|WS_VSCROLL,x,y,w,230);
        SetWindowTheme(c,L"DarkMode_CFD",nullptr);
        send(id,CB_SETITEMHEIGHT,WPARAM(-1),px(24)); send(id,CB_SETITEMHEIGHT,0,px(27));
    }
    void place(){
        RECT r{}; GetClientRect(owner,&r); MapWindowPoints(owner,nullptr,(POINT*)&r,2);
        MONITORINFO mi{sizeof(mi)}; GetMonitorInfo(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&mi);
        RECT a=mi.rcWork;
        dpi=GetDpiForWindow(owner); if(!dpi) dpi=96;
        bool side=editing==-2 && mode==1;
        int w=editing!=-2?454:side?335:mode==0?540:std::clamp(MulDiv(r.right-r.left,96,dpi)-48,650,940);
        int ht=editing!=-2?footerY()+32+margin:mode==0?354:std::clamp(MulDiv(r.bottom-r.top,96,dpi)-(side?30:54),450,side?1400:740);
        // Reserve the key and retry rows in the DPI calculation, not in the compact form.
        int fullHeight=ht+(editing!=-2 && !withKey?keyOptionsY()-optionsY():0);
        dpi=std::min({dpi,MulDiv(a.right-a.left,96,w),MulDiv(a.bottom-a.top,96,fullHeight)});
        width=w;height=ht;split=mode==2?w-246:w;
        int x=side?r.left:(r.left+r.right-px(w))/2;
        int y=side?r.top+px(30):mode==0 && editing==-2?r.top+px(95):(r.top+r.bottom-px(ht)+px(30))/2;
        x=std::max<int>(a.left,std::min<int>(x,a.right-px(w)));
        y=std::max<int>(a.top,std::min<int>(y,a.bottom-px(ht)));
        SetWindowPos(h,nullptr,x,y,px(w),px(ht),SWP_NOZORDER|SWP_NOACTIVATE);
        int corner=side?1:2; DwmSetWindowAttribute(h,33,&corner,sizeof(corner));
    }
    void refreshDetails(){
        if(mode==2){
            ShowWindow(ctl(Connect),index()!=-2?SW_SHOWNA:SW_HIDE);
            ShowWindow(ctl(Edit),index()>=0?SW_SHOWNA:SW_HIDE);
        }
        InvalidateRect(h,nullptr,FALSE);
    }
    bool section(int i){return mode==1 && !onlyStars && filter.empty() && (i==0 || row(i-1).group!=row(i).group);}
    void update(int keep=-2){
        error.clear();
        Str q=text(ctl(Search));
        auto contains=[&](const Str& s){return q.empty() || FindNLSStringEx(LOCALE_NAME_USER_DEFAULT,FIND_FROMSTART|NORM_IGNORECASE,s.c_str(),-1,q.c_str(),-1,nullptr,nullptr,nullptr,0)>=0;};
        send(List,WM_SETREDRAW,FALSE); send(List,LB_RESETCONTENT); rows.clear();
        bool exact=false;
        for(int i=0;i<int(db.items.size());++i){
            auto& p=db.items[i];
            if((onlyStars && !p.favorite) || (!filter.empty() && p.group!=filter)) continue;
            if(contains(p.name)||contains(p.address)||contains(p.group)) rows.push_back(i);
            if(p.address==q) exact=true;
        }
        std::stable_sort(rows.begin(),rows.end(),[&](int a,int b){
            auto& x=db.items[a];auto& y=db.items[b];
            if((x.address==q)!=(y.address==q)) return x.address==q;
            if(mode==1 && !onlyStars && x.group!=y.group) return x.group<y.group;
            return x.favorite>y.favorite;
        });
        if(!exact && q.find(L'@')!=Str::npos && ssh_valid(q.c_str(),0,L"")){
            quick=Profile{}; quick.address=q;quick.name=q.substr(q.find(L'@')+1); rows.insert(rows.begin(),-1);
        }
        int sel=0;
        for(int i=0;i<int(rows.size());++i){
            if(rows[i]==keep) sel=i;
            send(List,LB_ADDSTRING,0,LPARAM(row(i).name.c_str()));
            send(List,LB_SETITEMHEIGHT,i,px((mode==1?47:36)+(section(i)?24:0)));
        }
        send(List,LB_SETCURSEL,sel); send(List,WM_SETREDRAW,TRUE);
        ShowWindow(ctl(List),rows.empty()?SW_HIDE:SW_SHOWNA);
        InvalidateRect(ctl(List),nullptr,TRUE);refreshDetails();
    }
    void collectGroups(){
        groups.clear();
        for(auto& p:db.items) if(!p.group.empty()) groups.push_back(p.group);
        std::sort(groups.begin(),groups.end());groups.erase(std::unique(groups.begin(),groups.end()),groups.end());
    }
    void fillGroups(){
        send(Groups,CB_ADDSTRING,0,LPARAM(L"Все группы"));
        for(auto& g:groups) send(Groups,CB_ADDSTRING,0,LPARAM(g.c_str()));
        send(Groups,CB_SETCURSEL,0);
    }
    void refreshAfterImport(){
        // Keep the active manager and its controls alive while the preview unwinds.
        // The importing guard suppresses synchronous search/filter notifications.
        if(mode) send(Groups,CB_RESETCONTENT);
        collectGroups();
        if(mode) fillGroups();
        SetWindowText(ctl(Search),L"");
        filter.clear();onlyStars=false;update();
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_ERASE);
    }
    void build(int edit=-2,int keep=-2){
        building=true;
        SendMessage(h,WM_SETREDRAW,FALSE,0);
        while(HWND c=GetWindow(h,GW_CHILD)) DestroyWindow(c);
        editing=edit;error.clear();
        if(editing!=-2){
            withKey=(edit<0?quick:db.items[edit]).auth==2;
            wide=ssh_wide_editor();
        }
        place();fonts();
        collectGroups();
        int w=width;
        button(Close,L"Закрыть",w-42,9,30);
        if(editing!=-2){
            const Profile& p=edit<0?quick:db.items[edit];
            color=p.color;favorite=p.favorite;
            if(edit>=0) button(Remove,L"Удалить",w-134,9,84);
            int len=w-margin-column;
            input(Name,p.name,column+8,firstRow+5,len-16,96);
            input(Address,p.address,column+8,firstRow+pitch+5,len-16,512);
            input(Group,p.group,column+8,firstRow+2*pitch+5,len-16-(groups.empty()?0:pitch),96);
            if(!groups.empty()) button(Groups,L"Группы",w-margin-30,firstRow+2*pitch,30);
            combo(Auth,column,firstRow+3*pitch,len);
            for(auto m:methods) send(Auth,CB_ADDSTRING,0,LPARAM(m));
            send(Auth,CB_SETCURSEL,p.auth);
            input(Key,p.key,column+8,firstRow+4*pitch+5,len-16-80,32767);
            button(Browse,L"Обзор…",w-margin-74,firstRow+4*pitch,74);
            HWND retry=child(Retry,L"BUTTON",L"Повторить вход через 10 с при обрыве",
                             BS_AUTOCHECKBOX,column,retryY(),len,retryHeight);
            SetWindowTheme(retry,L"",L"");
            retryTouched=false;
            send(Retry,BM_SETCHECK,p.consent.empty()?BST_UNCHECKED:BST_CHECKED);
            for(int i=0;i<int(std::size(colors));++i) button(Swatch+i,L"Цвет",0,0,30);
            button(Favorite,L"В избранном",0,0,130,32);
            button(Cancel,L"Отмена",0,0,84,32);
            button(Save,L"Сохранить",0,0,110,32);
            layoutEditor();
        }else{
            button(Import,L"Импорт…",w-220,9,82);
            button(Add,L"+ Новый",w-136,9,90);
            input(Search,L"",46,56,w-105,512);
            if(mode){
                button(All,L"Все",13,94,49,27); button(Stars,L"Избранное",66,94,36,27);
                combo(Groups,109,93,std::min(w-122,215));
                fillGroups();
            }
            int top=mode?129:91;
            HWND list=child(List,L"LISTBOX",L"",WS_VSCROLL|LBS_NOTIFY|LBS_NOINTEGRALHEIGHT|LBS_OWNERDRAWVARIABLE|LBS_HASSTRINGS,8,top,split-16,height-top-51);
            SetWindowTheme(list,L"DarkMode_Explorer",nullptr);
            SetWindowSubclass(list,listProc,1,DWORD_PTR(this));
            if(mode==2){
                button(Connect,L"Подключиться",split+16, height-134,214,35);
                button(Edit,L"Изменить",split+16,height-93,214,33);
            }
            int x=w-332;
            button(Palette,L"Палитра",x+8,height-38,74);
            button(Drawer,L"Панель",x+84,height-38,70);
            button(Catalog,L"Каталог",x+156,height-38,72);
            button(Preferred,L"Вид при открытии",x+230,height-38,94);
            filter.clear();onlyStars=false;update(keep);
        }
        building=false;SendMessage(h,WM_SETREDRAW,TRUE,0);
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_ERASE);
        SetFocus(ctl(edit==-2?Search:Name));
    }
    // Reflow existing controls in place: layout changes must not reset the draft.
    void layoutEditor(){
        if(!building) place();
        for(int id:{Key,Browse,Retry}) ShowWindow(ctl(id),withKey?SW_SHOWNA:SW_HIDE);
        constexpr int gap=8, favoriteWidth=130;
        int right=width-margin, y=footerY(), colorEnd=wide?right-favoriteWidth-gap:right;
        for(int i=0;i<int(std::size(colors));++i){
            int x=column+MulDiv(i,colorEnd-column-30,int(std::size(colors))-1);
            MoveWindow(ctl(Swatch+i),px(x),px(optionsY()),px(30),px(30),FALSE);
        }
        int half=(right-margin-gap)/2;
        int cancelWidth=wide?half:84, saveWidth=wide?half:110;
        MoveWindow(ctl(Favorite),px(wide?right-favoriteWidth:margin),px(wide?optionsY():y),px(favoriteWidth),px(wide?30:32),FALSE);
        MoveWindow(ctl(Cancel),px(right-saveWidth-gap-cancelWidth),px(y),px(cancelWidth),px(32),FALSE);
        MoveWindow(ctl(Save),px(right-saveWidth),px(y),px(saveWidth),px(32),FALSE);
        if(!building) RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_ERASE);
    }
    void drawItem(DRAWITEMSTRUCT& d){
        RECT r=d.rcItem; HDC dc=d.hDC;int id=d.CtlID;
        bool focus=d.itemState&ODS_FOCUS;
        if(id==List){
            if(d.itemID>=rows.size()) return;
            int i=d.itemID;
            Profile& p=row(i);
            box(dc,r,panel,panel);
            if(section(i)){
                RECT t=r;t.left+=px(10);t.bottom=t.top+px(24);
                label(dc,t,p.group.empty()?L"Без группы":p.group,captionFont,muted);r.top=t.bottom;
            }
            bool selected=d.itemState&ODS_SELECTED;
            int x=r.left+px(10),y=(r.top+r.bottom)/2;
            unsigned bg=selected?0x25394a:panel;
            box(dc,r,bg,selected&&focus?jade:bg,px(8));
            for(int dy:{-8,2}){
                RECT icon{x,y+px(dy),x+px(17),y+px(dy+6)};
                box(dc,icon,bg,colors[p.color],px(3));
                RECT dot{x+px(3),icon.top+px(2),x+px(6),icon.top+px(4)};box(dc,dot,colors[p.color],colors[p.color]);
            }
            RECT star=r;star.left=r.right-px(36);
            if(rows[i]>=0) label(dc,star,p.favorite?L"\uE735":L"\uE734",symbol,p.favorite?0xffce79:muted,DT_CENTER);
            r.left=x+px(27);r.right=star.left;
            RECT addr=r;
            if(mode==1){r.bottom=y;addr.top=y;}
            else {r.right=r.left+(r.right-r.left)*45/100;addr.left=r.right+px(6);}
            label(dc,r,p.name,normal);label(dc,addr,p.address,captionFont,muted,mode==1?DT_LEFT:DT_RIGHT);
            return;
        }
        if(d.CtlType==ODT_COMBOBOX){
            unsigned bg=(d.itemState&ODS_SELECTED)?active:field;
            box(dc,r,bg,focus?jade:bg);r.left+=px(7);
            if(d.itemID!=UINT(-1)) label(dc,r,id==Auth?methods[d.itemID]:d.itemID?groups[d.itemID-1]:Str(L"Все группы"),normal);
            return;
        }
        bool primary=id==Save || id==Connect;
        bool chosen=(id==Palette+mode)||(id==All&&!onlyStars&&filter.empty())||(id==Stars&&onlyStars)||(id==Favorite&&favorite);
        bool hot=GetProp(d.hwndItem,L"JadeHover") || (d.itemState&(ODS_HOTLIGHT|ODS_SELECTED));
        box(dc,r,panel,panel);
        unsigned bg=primary?(hot?0x8df1cb:jade):hot?0x29364b:chosen?active:(id==Cancel||id==Browse)?0x222d40:panel;
        unsigned fg=primary?field:id==Remove?red:chosen||id==Add?jade:ink;
        box(dc,r,bg,focus?(primary?ink:jade):bg,px(8));
        if(id>=Swatch){
            int i=id-Swatch; InflateRect(&r,-px(5),-px(5));box(dc,r,colors[i],colors[i],px(22));
            if(i==color) label(dc,r,L"\uE73E",symbol,field,DT_CENTER);
        }else if(id==Close || id==Stars || id==Groups){
            label(dc,r,id==Close?L"\uE711":id==Groups?L"\uE70D":L"\uE735",symbol,id==Stars?0xffce79:muted,DT_CENTER);
        }else if(id==Preferred){
            label(dc,r,db.preferred==mode?L"По умолчанию":L"Сделать осн.",captionFont,db.preferred==mode?jade:muted,DT_CENTER);
        }else {
            Str title=text(d.hwndItem);
            if(id==Favorite) title=(favorite?L"★  ":L"☆  ")+title;
            label(dc,r,title,id>=Palette&&id<=Catalog?captionFont:normal,fg,DT_CENTER);
        }
    }
    void paint(HDC dc){
        int w=width;
        box(dc,rect(0,0,w,height),panel,line);
        auto fieldBox=[&](int id,int x,int y,int len,int ht=34){
            bool focus=GetFocus()==ctl(id);
            box(dc,rect(x,y,len,ht),field,focus?jade:line,px(9));
        };
        if(editing!=-2){
            label(dc,rect(margin,8,w-160,32),editing<0?L"Новый сервер":L"Профиль SSH",heading);
            auto caption=[&](int y,LPCWSTR title){label(dc,rect(margin,y,column-margin-6,rowHeight),title,captionFont,muted);};
            int len=w-margin-column;
            caption(firstRow,L"Название");fieldBox(Name,column,firstRow,len,rowHeight);
            caption(firstRow+pitch,L"Адрес");fieldBox(Address,column,firstRow+pitch,len,rowHeight);
            caption(firstRow+2*pitch,L"Группа");fieldBox(Group,column,firstRow+2*pitch,len-(groups.empty()?0:pitch),rowHeight);
            caption(firstRow+3*pitch,L"Вход");
            if(withKey){caption(firstRow+4*pitch,L"Ключ");fieldBox(Key,column,firstRow+4*pitch,len-80,rowHeight);}
            int method=int(send(Auth,CB_GETCURSEL));
            LPCWSTR hint=withKey?L"Сохранится только путь к закрытому ключу.":
                         method==1?L"Пароль запрашивается при входе и не сохраняется.":
                         method==3?L"Нужен запущенный SSH-агент с добавленным ключом.":L"Способ входа выберет OpenSSH.";
            int hintY=withKey?retryY()-19:optionsY()-26;
            if(error.empty()) label(dc,rect(column,hintY,len,19),hint,captionFont,muted);
            else label(dc,rect(margin,hintY,w-2*margin,19),error,captionFont,red);
            caption(optionsY(),L"Цвет");
            if(!wide) box(dc,rect(margin,footerY()-11,w-2*margin,1),line,line);
            return;
        }
        label(dc,rect(14,8,w-236,31),titles[mode],heading);
        fieldBox(Search,13,49,w-26);
        label(dc,rect(18,49,27,34),L"\uE721",symbol,muted,DT_CENTER);
        label(dc,rect(w-53,49,36,34),L"Esc",captionFont,muted,DT_CENTER);
        if(rows.empty()){
            int y=mode?161:129;
            label(dc,rect(14,y,split-28,28),db.items.empty()?L"Пока нет сохранённых серверов":L"Нет совпадений",normal,ink,DT_CENTER);
            label(dc,rect(14,y+28,split-28,26),L"Введите user@host или добавьте профиль.",captionFont,muted,DT_CENTER);
        }
        if(mode==2){
            box(dc,rect(split,129,1,height-176),line,line);
            int x=split+16;
            if(index()==-2) label(dc,rect(x,132,214,30),L"Выберите сервер",normal,muted);
            else{
                auto& p=row(selection());
                label(dc,rect(x,132,214,29),p.name,heading,colors[p.color]);
                auto detail=[&](int y,LPCWSTR title,const Str& value){
                    label(dc,rect(x,y,214,19),title,captionFont,muted);label(dc,rect(x,y+18,214,24),value,normal);
                };
                detail(168,L"Адрес",p.address);detail(216,L"Группа",p.group.empty()?L"Без группы":p.group);detail(264,L"Вход",methods[p.auth]);
            }
        }
        box(dc,rect(1,height-46,w-2,1),line,line);
        if(w>450) label(dc,rect(14,height-43,w-350,40),mode?std::to_wstring(rows.size())+L" из "+std::to_wstring(db.items.size()):Str(L"↑ ↓  Выбор      Enter  Открыть"),captionFont,muted);
    }
    bool persist(Profiles items,int view){
        if(db.commit(std::move(items),view)) return true;
        MessageBox(h,L"Не удалось сохранить профили. Проверьте доступ к папке и откройте менеджер заново: файл мог измениться.",L"SSH",MB_OK|MB_ICONWARNING);
        return false;
    }
    void save(){
        Profile p;
        p.address=text(ctl(Address));p.name=text(ctl(Name));p.group=text(ctl(Group));
        p.color=color;p.favorite=favorite;p.auth=int(send(Auth,CB_GETCURSEL));
        if(p.auth==2) p.key=text(ctl(Key));
        if(!ssh_valid(p.address.c_str(),p.auth,p.key.c_str())){
            error=p.auth==2?L"Проверьте адрес user@host:порт и путь к ключу.":L"Проверьте адрес. Пример: user@host:22";
            SetFocus(ctl(p.auth==2&&p.key.empty()?Key:Address));InvalidateRect(h,nullptr,FALSE);return;
        }
        if(p.name.empty()) p.name=p.address.substr(p.address.find(L'@')+1,96);
        const Profile* original=editing>=0 && !retryTouched?&db.items[editing]:nullptr;
        if(!setRetry(p,withKey && send(Retry,BM_GETCHECK)==BST_CHECKED,original)){
            error=L"Не удалось включить повторный вход.";
            InvalidateRect(h,nullptr,FALSE);return;
        }
        for(int j=0;j<int(db.items.size());++j){
            const auto& other=db.items[j];
            if(j!=editing && (!p.consent.empty() || !other.consent.empty()) && route(p)==route(other)){
                error=L"Для повторного входа задайте профилю уникальное имя.";
                InvalidateRect(h,nullptr,FALSE);return;
            }
        }
        auto next=db.items;int i=editing;
        if(i<0){i=0;next.insert(next.begin(),p);}else next[i]=p;
        if(persist(std::move(next),db.preferred)) build(-2,i);
    }
    void close(){HWND parent=owner; DestroyWindow(h);if(IsWindow(parent)){SetActiveWindow(parent);SetFocus(parent);}}
    void connect(){
        int i=index();
        if(i==-2) return;
        Profile p=i<0?quick:db.items[i];
        if(ssh_open(owner,p.name.c_str(),p.address.c_str(),p.auth,p.key.c_str(),colors[p.color],i>=0) && h) close();
    }
    void toggle(int i){
        if(i<0) return;
        auto next=db.items;next[i].favorite=!next[i].favorite;
        if(persist(std::move(next),db.preferred)) update(i);
    }
    void resetRetry(){
        retryTouched=true;
        send(Retry,BM_SETCHECK,BST_UNCHECKED);
    }
    void action(int id,int code=0){
        if(building || importing) return;
        if(code==EN_SETFOCUS || code==EN_KILLFOCUS){InvalidateRect(h,nullptr,FALSE);return;}
        if(code==EN_CHANGE){
            InvalidateRect(ctl(id),nullptr,TRUE);
            if(id==Search) update();
            if(id==Name || id==Address || id==Key) resetRetry();
            return;
        }
        if(id==List){
            if(code==LBN_SELCHANGE) refreshDetails();
            if(code==LBN_DBLCLK && mode==2) connect();
            return;
        }
        if(code==CBN_SELCHANGE){
            InvalidateRect(ctl(id),nullptr,FALSE);
            if(id==Auth){
                error.clear();
                bool key=send(Auth,CB_GETCURSEL)==2;
                if(withKey!=key) resetRetry();
                withKey=key;layoutEditor();
            }
            if(id==Groups){int n=int(send(Groups,CB_GETCURSEL));filter=n>0?groups[n-1]:Str{};onlyStars=false;update();InvalidateRect(ctl(Stars),nullptr,FALSE);InvalidateRect(ctl(All),nullptr,FALSE);}
            return;
        }
        if(code) return;
        if(id==Close || id==Cancel){if(editing!=-2) build(-2,editing);else close();return;}
        if(editing!=-2){
            if(id>=Swatch && id<Swatch+int(std::size(colors))){InvalidateRect(ctl(Swatch+color),nullptr,FALSE);color=id-Swatch;InvalidateRect(ctl(id),nullptr,FALSE);}
            if(id==Retry){retryTouched=true;return;}
            if(id==Favorite){favorite=!favorite;InvalidateRect(ctl(id),nullptr,FALSE);}
            if(id==Groups){
                HMENU menu=CreatePopupMenu();int i=0;
                for(auto& g:groups) AppendMenu(menu,MF_STRING,++i,g.c_str());
                RECT r;GetWindowRect(ctl(Group),&r);
                int n=TrackPopupMenu(menu,TPM_RETURNCMD,r.left,r.bottom,0,h,nullptr);
                DestroyMenu(menu);if(n) SetWindowText(ctl(Group),groups[n-1].c_str());
            }
            if(id==Browse){
                Str path(32768,0); OPENFILENAME of{};of.lStructSize=sizeof(of);of.hwndOwner=h;
                of.lpstrFile=path.data();of.nMaxFile=DWORD(path.size());of.lpstrTitle=L"Выберите закрытый ключ SSH";
                of.Flags=OFN_FILEMUSTEXIST|OFN_NOCHANGEDIR|OFN_DONTADDTORECENT|OFN_PATHMUSTEXIST;
                if(GetOpenFileName(&of)) SetWindowText(ctl(Key),path.c_str());
            }
            if(id==Save) save();
            if(id==Remove && editing>=0 && MessageBox(h,(L"Удалить профиль «"+db.items[editing].name+L"»?").c_str(),L"SSH",MB_YESNO|MB_DEFBUTTON2|MB_ICONWARNING)==IDYES){
                auto next=db.items;next.erase(next.begin()+editing);
                if(persist(std::move(next),db.preferred)) build();
            }
            return;
        }
        switch(id){
        case Import:openImport();return;
        case Add:quick=Profile{};quick.address=text(ctl(Search));quick.group=filter;build(-1);break;
        case Edit:if(index()>=0) build(index());break;
        case Connect:connect();break;
        case All:case Stars:onlyStars=id==Stars;filter.clear();send(Groups,CB_SETCURSEL,0);update();InvalidateRect(ctl(Stars),nullptr,FALSE);InvalidateRect(ctl(All),nullptr,FALSE);break;
        case Palette:case Catalog:case Drawer:mode=id-Palette;build();break;
        case Preferred:if(db.preferred!=mode && persist(db.items,mode)) InvalidateRect(ctl(id),nullptr,FALSE);break;
        }
        if(h && (id==Stars || id==All)) SetFocus(ctl(Search));
    }
};
// Only the desktop UI thread owns windows. No model or GDI resources until first invocation.
UI* ui=nullptr;
#include "ssh_import_ui.inl"

LRESULT CALLBACK listProc(HWND h,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR,DWORD_PTR data){
    auto& u=*reinterpret_cast<UI*>(data);
    if(u.importing && (msg==WM_LBUTTONDOWN || msg==WM_LBUTTONDBLCLK)) return 0;
    if(msg==WM_LBUTTONDOWN || msg==WM_LBUTTONDBLCLK){
        LRESULT hit=SendMessage(h,LB_ITEMFROMPOINT,0,lp);int i=LOWORD(hit);
        if(HIWORD(hit) || i>=int(u.rows.size())) return 0;
        RECT r{};SendMessage(h,LB_GETITEMRECT,i,LPARAM(&r));
        if(GET_Y_LPARAM(lp)>=r.bottom || (u.section(i) && GET_Y_LPARAM(lp)<r.top+u.px(24))) return 0;
        if(GET_X_LPARAM(lp)>=r.right-u.px(36) && u.rows[i]>=0){if(msg==WM_LBUTTONDOWN)u.toggle(u.rows[i]);return 0;}
        SetFocus(h);SendMessage(h,LB_SETCURSEL,i,0);u.refreshDetails();
        if(u.mode!=2 || msg==WM_LBUTTONDBLCLK) u.connect();
        return 0;
    }
    return DefSubclassProc(h,msg,wp,lp);
}
LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    if(!ui) return DefWindowProc(h,msg,wp,lp);
    auto& u=*ui;
    switch(msg){
    case WM_ERASEBKGND:return 1;
    case WM_PAINT:{PAINTSTRUCT ps;HDC dc=BeginPaint(h,&ps);if(u.normal)u.paint(dc);EndPaint(h,&ps);return 0;}
    case WM_CTLCOLORBTN:case WM_CTLCOLORSTATIC:
        if(GetDlgCtrlID(HWND(lp))!=Retry) break;
        SetTextColor(HDC(wp),rgb(ink));SetBkColor(HDC(wp),rgb(panel));
        SetDCBrushColor(HDC(wp),rgb(panel));return LRESULT(GetStockObject(DC_BRUSH));
    case WM_CTLCOLOREDIT:case WM_CTLCOLORLISTBOX:{
        HDC dc=HDC(wp);SetTextColor(dc,rgb(ink));SetBkColor(dc,rgb(field));
        if(GetDlgCtrlID(HWND(lp))==List){SetDCBrushColor(dc,rgb(panel));return LRESULT(GetStockObject(DC_BRUSH));}
        return LRESULT(u.dark);
    }
    case WM_MEASUREITEM:reinterpret_cast<MEASUREITEMSTRUCT*>(lp)->itemHeight=u.px(30);return TRUE;
    case WM_DRAWITEM:u.drawItem(*reinterpret_cast<DRAWITEMSTRUCT*>(lp));return TRUE;
    case WM_COMMAND:u.action(LOWORD(wp),HIWORD(wp));return 0;
    case WM_CLOSE:u.action(Close);return 0;
    case WM_NCDESTROY:
        for(auto f:{u.normal,u.captionFont,u.heading,u.symbol}) if(f) DeleteObject(f);
        DeleteObject(u.dark);delete ui;ui=nullptr;break;
    }
    return DefWindowProc(h,msg,wp,lp);
}
} // namespace

namespace spaces {
Text path(bool create) { return dataPath(L"workspaces.v1", create); }

Text identity(const Text& name, const Text& address, int auth, const Text& key) {
    HCRYPTPROV provider{};
    HCRYPTHASH hash{};
    if (!CryptAcquireContextW(&provider, nullptr, nullptr, PROV_RSA_AES, CRYPT_VERIFYCONTEXT)) return {};
    bool ok = CryptCreateHash(provider, CALG_SHA_256, 0, 0, &hash) != FALSE;
    // Null separators are unambiguous: profile fields reject embedded NUL.
    const Text method = std::to_wstring(auth);
    for (auto field : {&name, &address, &method, &key})
        ok = ok && CryptHashData(hash, reinterpret_cast<const BYTE*>(field->c_str()),
                                 DWORD((field->size() + 1) * sizeof(wchar_t)), 0);
    BYTE digest[32]{};
    DWORD size = sizeof(digest);
    ok = ok && CryptGetHashParam(hash, HP_HASHVAL, digest, &size, 0) && size == sizeof(digest);
    if (hash) CryptDestroyHash(hash);
    CryptReleaseContext(provider, 0);
    if (!ok) return {};
    Text result;
    constexpr auto hex = L"0123456789abcdef";
    for (auto b : digest) { result += hex[b >> 4]; result += hex[b & 15]; }
    return result;
}

static bool resolve(const Store& db, std::vector<Profile>& refs) {
    for (const auto& p : db.items) {
        if (std::none_of(refs.begin(), refs.end(), [&](const auto& ref){return ref.name == p.name;})) continue;
        const auto id = identity(p.name, p.address, p.auth, p.key);
        // Validate the address only. Accessing a key (possibly on a mapped drive)
        // is the job of ssh_new, after the user has reviewed the endpoints.
        if (id.empty() || !ssh_valid(p.address.c_str(), 1, L"")) continue;
        for (auto& ref : refs) if (ref.name == p.name && ref.id == id) {
            if (!ref.address.empty()) return false;
            ref.address = p.address; ref.auth = p.auth; ref.key = p.key; ref.color = colors[p.color];
        }
    }
    return true;
}
bool resolve(std::vector<Profile>& refs) {
    if (refs.empty()) return true;
    Store db;
    return db.load() && resolve(db, refs);
}

// Metadata only, in memory. A replacement at the same path, even with the
// same size and timestamp, must not inherit a running session's countdown.
static Text keyStamp(const Text& key) {
    if (key.size()<4 || GetDriveTypeW((key.substr(0,2)+L"\\").c_str())!=DRIVE_FIXED) return {};
    HANDLE f=CreateFileW(key.c_str(),FILE_READ_ATTRIBUTES,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
                         nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
    if (f==INVALID_HANDLE_VALUE) return {};
    BY_HANDLE_FILE_INFORMATION info{};
    bool ok=GetFileType(f)==FILE_TYPE_DISK && GetFileInformationByHandle(f,&info);
    CloseHandle(f);
    if (!ok || (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) ||
        !(info.nFileIndexLow || info.nFileIndexHigh)) return {};
    Text stamp;
    for (auto v : {info.dwVolumeSerialNumber,info.nFileIndexHigh,info.nFileIndexLow,
                   info.nFileSizeHigh,info.nFileSizeLow,info.ftLastWriteTime.dwHighDateTime,
                   info.ftLastWriteTime.dwLowDateTime}) stamp+=L":"+std::to_wstring(v);
    return stamp;
}
Text retryToken(const Text& id) {
    Store db;
    if (id.size() != 64 || !db.load(false)) return {};
    // Resolve against this same snapshot, never a second read after an edit.
    for (const auto& p : db.items) {
        if (p.consent.empty() || p.consent.compare(32, 64, id)) continue;
        std::vector<Profile> refs{{id, p.name}};
        if (!resolve(db, refs) || refs[0].auth != 2 || refs[0].key != p.key ||
            refs[0].address != p.address) return {};
        auto generation = p.consent.substr(0, 32);
        const auto stamp = keyStamp(p.key);
        return stamp.empty() ? Text{} : generation + stamp;
    }
    return {};
}
} // namespace spaces

bool ssh_wide_editor(){
    Str file=dataPath(layoutFile,false);
    if(file.empty()) return false;
    HANDLE f=CreateFile(file.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
    if(f==INVALID_HANDLE_VALUE) return false;
    // Read one byte beyond the only accepted wide token to reject trailing junk.
    char bytes[6]; DWORD n=0;
    bool wide=ReadFile(f,bytes,sizeof(bytes),&n,nullptr) && std::string_view(bytes,n)=="wide\n";
    CloseHandle(f);
    return wide;
}

void ssh_set_wide_editor(HWND owner,bool wide){
    if(!writeLayout(wide)){
        MessageBox(owner,L"Не удалось сохранить вид формы SSH. Проверьте доступ к папке настроек.",L"SSH",MB_OK|MB_ICONWARNING);
        return;
    }
    if(ui && ui->owner==owner && ui->editing!=-2){
        ui->wide=wide;
        ui->layoutEditor();
    }
}

extern "C" void ssh_manager(HWND owner,int mode){
    if(ui && ui->importing) return;
    if(ui && ui->owner!=owner) DestroyWindow(ui->h);
    bool fresh=!ui;
    if(fresh){
        WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=proc;
        wc.hCursor=LoadCursor(nullptr,IDC_ARROW);wc.lpszClassName=L"VulporynSSH";wc.style=CS_DROPSHADOW;
        if(!RegisterClass(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return;
        HWND h=CreateWindowEx(WS_EX_TOOLWINDOW,wc.lpszClassName,L"SSH-подключения",WS_POPUP|WS_CLIPCHILDREN,0,0,0,0,owner,nullptr,wc.hInstance,nullptr);
        if(!h) return;
        ui=new UI;ui->owner=owner;ui->h=h;ui->dark=CreateSolidBrush(rgb(field));ui->db.readable=ui->db.load();
    }
    if(ui->editing==-2){ui->mode=mode>=0&&mode<=2?mode:ui->db.preferred;ui->build();}
    ShowWindow(ui->h,SW_SHOW);SetActiveWindow(ui->h);
    SetFocus(ui->ctl(ui->editing==-2?Search:Name));
    if(fresh && !ui->db.readable) MessageBox(ui->h,L"Не удалось прочитать профили SSH. Сохранение отключено. Проверьте файл ssh-profiles.v1.",L"SSH",MB_ICONWARNING);
}

extern "C" bool ssh_filter(MSG* m){
    if(ui && m && ui->importing) return import_ui::filter(*m);
    if(!ui || !m || (m->hwnd!=ui->h && !IsChild(ui->h,m->hwnd)) || (m->message!=WM_KEYDOWN && m->message!=WM_SYSKEYDOWN)) return false;
    auto& u=*ui;int id=GetDlgCtrlID(m->hwnd);int key=int(m->wParam);
    // A held activation/dismissal key must not reach the restored manager.
    if((m->lParam & (1L<<30)) && (key==VK_RETURN || key==VK_ESCAPE || (id==Import && key==VK_SPACE))) return true;
    if(key==VK_RETURN && id!=Import && u.editing==-2 && GetFocus()==u.ctl(Import)) return true;
    int bind=keys::find(keys::chord(*m));bool shift=GetKeyState(VK_SHIFT)<0;
    if((id==Auth || (id==Groups && u.editing==-2)) && SendMessage(m->hwnd,CB_GETDROPPEDSTATE,0,0)) return false;
    if(key==VK_ESCAPE){u.action(Close);return true;}
    if(key==VK_TAB && (bind<0 || (bind!=keys::Palette && bind!=keys::Library && bind<keys::NewProfile))){HWND next=GetNextDlgTabItem(u.h,m->hwnd,shift);if(next) SetFocus(next);return true;}
    if(bind==keys::SelectAll && (id==Search || id==Name || id==Address || id==Group || id==Key)){u.send(id,EM_SETSEL,0,-1);return true;}
    if(key==VK_RETURN){
        if(id==Retry){u.send(Retry,BM_CLICK);return true;}
        if(id!=Auth && id!=List && !(id==Groups && u.editing==-2) && (GetWindowLong(m->hwnd,GWL_STYLE)&BS_TYPEMASK)==BS_OWNERDRAW) u.action(id);
        else if(u.editing!=-2) u.save();else u.connect();
        return true;
    }
    if(u.editing!=-2) return false;
    if(bind==keys::Palette||bind==keys::Library){u.action(bind==keys::Palette?Palette:Catalog);return true;}
    if(bind==keys::NewProfile){u.action(Add);return true;}
    if(bind==keys::EditProfile){u.action(Edit);return true;}
    if(id==List && bind==keys::Star){u.toggle(u.index());return true;}
    if(id==Search && (key==VK_UP || key==VK_DOWN)){
        if(!u.rows.empty()){
            int i=std::clamp(u.selection()+(key==VK_UP?-1:1),0,int(u.rows.size())-1);
            u.send(List,LB_SETCURSEL,i);u.refreshDetails();
        }
        return true;
    }
    return false;
}