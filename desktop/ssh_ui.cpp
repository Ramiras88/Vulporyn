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
#include <string>
#include <vector>
#include "keys.h"

extern "C" bool ssh_open(HWND,const wchar_t*,const wchar_t*,int,const wchar_t*,unsigned);
extern "C" bool ssh_valid(const wchar_t*,int,const wchar_t*);

namespace {
using Str = std::wstring;
using Profiles = std::vector<struct Profile>;
constexpr unsigned colors[]={0x5cdeb2,0x85bffa,0xc5a1ff,0xffbf69,0xff879c,0x76dce8};
constexpr auto panel=0x191f2e, field=0x101421, jade=0x5cdeb2, ink=0xe0e7f2,
               muted=0xa1b0c6, line=0x39455c, active=0x203b3d, red=0xff99a6;
constexpr const wchar_t* methods[]={L"Автоматически",L"Пароль",L"SSH-ключ",L"SSH-агент"};
constexpr const wchar_t* titles[]={L"Быстрое подключение",L"Серверы",L"SSH-подключения"};
enum Id { Search=101, Add, Close, List, Connect, Edit, All, Stars, Groups,
          Palette=110, Drawer, Catalog, Preferred,
          Name=201, Address, Group, Auth, Key, Browse, Favorite, Save, Cancel, Remove,
          Swatch=220 };
struct Profile {
    Str name,address,group,key;
    int auth=0, color=0;
    bool favorite=false;
};
Str text(HWND w){
    Str s(GetWindowTextLength(w)+1,L'\0');
    s.resize(GetWindowText(w,s.data(),int(s.size())));
    auto i=s.find_first_not_of(L" \t\r\n");
    return i==Str::npos ? Str{} : s.substr(i,s.find_last_not_of(L" \t\r\n")-i+1);
}
Str dataPath(){
    Str path(32768,0);
    SetLastError(ERROR_SUCCESS);
    DWORD n=GetEnvironmentVariable(L"VULPORYN_TEST_DIR",path.data(),DWORD(path.size()));
    bool test=n || GetLastError()!=ERROR_ENVVAR_NOT_FOUND;
    if(!test) n=GetEnvironmentVariable(L"LOCALAPPDATA",path.data(),DWORD(path.size()));
    if(!n || n>=path.size()) return {};
    path.resize(n);
    if(!test) path+=L"\\Vulporyn";
    if(!CreateDirectory(path.c_str(),nullptr) && GetLastError()!=ERROR_ALREADY_EXISTS) return {};
    return path+L"\\ssh-profiles.v1";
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
    bool load(){
        file=dataPath();
        if(!read(snapshot)) return false;
        if(snapshot.empty()) return true;
        if(snapshot.compare(0,4,L"VSH1") || snapshot[4]>2) return false;
        Profiles result;
        for(size_t i=5;i<snapshot.size();){
            if(snapshot.size()-i<7 || result.size()>=4096) return false;
            Profile p;
            p.auth=snapshot[i++]; p.color=snapshot[i++];
            if(p.auth>3 || p.color>=int(std::size(colors)) || snapshot[i]>1) return false;
            p.favorite=snapshot[i++]!=0;
            for(auto s:{&p.name,&p.address,&p.group,&p.key}){
                if(i==snapshot.size()) return false;
                size_t len=snapshot[i++];
                if(len>snapshot.size()-i || len>32767) return false;
                s->assign(snapshot,i,len); i+=len;
                if(s->find_first_of(L"\r\n\0",0,3)!=Str::npos) return false;
            }
            result.push_back(std::move(p));
        }
        preferred=snapshot[4]; items=std::move(result);
        return true;
    }
    bool commit(Profiles next,int view){
        if(!readable || next.size()>4096) return false;
        Str bytes=L"VSH1";
        bytes+=wchar_t(view);
        for(auto& p:next){
            bytes+=wchar_t(p.auth); bytes+=wchar_t(p.color); bytes+=wchar_t(p.favorite);
            for(auto s:{&p.name,&p.address,&p.group,&p.key}){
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
    bool favorite=false,building=false,onlyStars=false;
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
        int w=editing!=-2?460:side?335:mode==0?540:std::clamp(MulDiv(r.right-r.left,96,dpi)-48,650,940);
        int ht=editing!=-2?424:mode==0?354:std::clamp(MulDiv(r.bottom-r.top,96,dpi)-(side?30:54),450,side?1400:740);
        dpi=std::min({dpi,MulDiv(a.right-a.left,96,w),MulDiv(a.bottom-a.top,96,ht)});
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
    void build(int edit=-2,int keep=-2){
        building=true;
        SendMessage(h,WM_SETREDRAW,FALSE,0);
        while(HWND c=GetWindow(h,GW_CHILD)) DestroyWindow(c);
        editing=edit;error.clear();place();fonts();
        groups.clear();
        for(auto& p:db.items) if(!p.group.empty()) groups.push_back(p.group);
        std::sort(groups.begin(),groups.end());groups.erase(std::unique(groups.begin(),groups.end()),groups.end());
        int w=width;
        button(Close,L"Закрыть",w-42,9,30);
        if(editing!=-2){
            Profile p=edit<0?quick:db.items[edit];
            color=p.color;favorite=p.favorite;
            input(Name,p.name,24,76,w-48,96); input(Address,p.address,24,136,w-48,512);
            input(Group,p.group,24,196,169,96);
            if(!groups.empty()) button(Groups,L"Группы",196,191,30);
            combo(Auth,236,191,w-252);
            for(auto m:methods) send(Auth,CB_ADDSTRING,0,LPARAM(m));
            send(Auth,CB_SETCURSEL,p.auth);
            input(Key,p.key,24,256,w-141,32767);button(Browse,L"Обзор…",w-100,251,84);
            for(int i=0;i<int(std::size(colors));++i) button(Swatch+i,L"Цвет",16+i*32,300,30);
            button(Favorite,L"Избранное",w-159,300,143);
            button(Save,L"Сохранить",w-138,372,122,35);button(Cancel,L"Отмена",w-233,372,86,35);
            if(edit>=0) button(Remove,L"Удалить",16,372,90,35);
            keyState();
        }else{
            button(Add,L"+ Новый",w-136,9,90);
            input(Search,L"",46,56,w-105,512);
            if(mode){
                button(All,L"Все",13,94,49,27); button(Stars,L"Избранное",66,94,36,27);
                combo(Groups,109,93,std::min(w-122,215));
                send(Groups,CB_ADDSTRING,0,LPARAM(L"Все группы"));
                for(auto& g:groups) send(Groups,CB_ADDSTRING,0,LPARAM(g.c_str()));
                send(Groups,CB_SETCURSEL,0);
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
    void keyState(){
        bool enabled=send(Auth,CB_GETCURSEL)==2;
        for(int id:{Key,Browse}) ShowWindow(ctl(id),enabled?SW_SHOWNA:SW_HIDE);
        InvalidateRect(h,nullptr,FALSE);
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
        unsigned bg=primary?(hot?0x8df1cb:jade):hot?0x29364b:chosen?active:panel;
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
        auto fieldBox=[&](int id,int x,int y,int len,LPCWSTR hint){
            bool focus=GetFocus()==ctl(id);
            box(dc,rect(x,y,len,34),field,focus?jade:line,px(9));
            (void)hint;
        };
        if(editing!=-2){
            label(dc,rect(16,8,w-70,32),editing<0?L"Новый сервер":L"Профиль",heading);
            label(dc,rect(16,46,200,21),L"Название",captionFont,muted);fieldBox(Name,16,69,w-32,L"Домашний сервер");
            label(dc,rect(16,106,200,21),L"Адрес",captionFont,muted);fieldBox(Address,16,129,w-32,L"user@host:22");
            label(dc,rect(16,166,200,21),L"Группа",captionFont,muted);fieldBox(Group,16,189,groups.empty()?210:180,L"Без группы");
            label(dc,rect(236,166,200,21),L"Вход",captionFont,muted);
            if(send(Auth,CB_GETCURSEL)==2){
                label(dc,rect(16,226,250,21),L"Файл закрытого ключа",captionFont,muted);fieldBox(Key,16,249,w-124,L"Путь к файлу");
            }else label(dc,rect(16,232,w-32,32),L"При необходимости OpenSSH запросит пароль в терминале.",normal,muted);
            label(dc,rect(16,336,w-32,29),error,captionFont,red);
            return;
        }
        label(dc,rect(14,8,w-148,31),titles[mode],heading);
        fieldBox(Search,13,49,w-26,L"Имя или user@host:port");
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
        auto next=db.items;int i=editing;
        if(i<0){i=0;next.insert(next.begin(),p);}else next[i]=p;
        if(persist(std::move(next),db.preferred)) build(-2,i);
    }
    void close(){HWND parent=owner; DestroyWindow(h);if(IsWindow(parent)){SetActiveWindow(parent);SetFocus(parent);}}
    void connect(){
        if(index()==-2) return;
        Profile p=row(selection());
        if(ssh_open(owner,p.name.c_str(),p.address.c_str(),p.auth,p.key.c_str(),colors[p.color]) && h) close();
    }
    void toggle(int i){
        if(i<0) return;
        auto next=db.items;next[i].favorite=!next[i].favorite;
        if(persist(std::move(next),db.preferred)) update(i);
    }
    void action(int id,int code=0){
        if(building) return;
        if(code==EN_SETFOCUS || code==EN_KILLFOCUS){InvalidateRect(h,nullptr,FALSE);return;}
        if(code==EN_CHANGE){
            InvalidateRect(ctl(id),nullptr,TRUE);
            if(id==Search) update();
            return;
        }
        if(id==List){
            if(code==LBN_SELCHANGE) refreshDetails();
            if(code==LBN_DBLCLK && mode==2) connect();
            return;
        }
        if(code==CBN_SELCHANGE){
            InvalidateRect(ctl(id),nullptr,FALSE);
            if(id==Auth) keyState();
            if(id==Groups){int n=int(send(Groups,CB_GETCURSEL));filter=n>0?groups[n-1]:Str{};onlyStars=false;update();InvalidateRect(ctl(Stars),nullptr,FALSE);InvalidateRect(ctl(All),nullptr,FALSE);}
            return;
        }
        if(code) return;
        if(id==Close || id==Cancel){if(editing!=-2) build(-2,editing);else close();return;}
        if(editing!=-2){
            if(id>=Swatch && id<Swatch+int(std::size(colors))){InvalidateRect(ctl(Swatch+color),nullptr,FALSE);color=id-Swatch;InvalidateRect(ctl(id),nullptr,FALSE);}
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
LRESULT CALLBACK listProc(HWND h,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR,DWORD_PTR data){
    auto& u=*reinterpret_cast<UI*>(data);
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

extern "C" void ssh_manager(HWND owner,int mode){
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
    if(!ui || !m || (m->hwnd!=ui->h && !IsChild(ui->h,m->hwnd)) || (m->message!=WM_KEYDOWN && m->message!=WM_SYSKEYDOWN)) return false;
    auto& u=*ui;int id=GetDlgCtrlID(m->hwnd);int key=int(m->wParam);
    int bind=keys::find(keys::chord(*m));bool shift=GetKeyState(VK_SHIFT)<0;
    if((id==Auth || (id==Groups && u.editing==-2)) && SendMessage(m->hwnd,CB_GETDROPPEDSTATE,0,0)) return false;
    if(key==VK_ESCAPE){u.action(Close);return true;}
    if(key==VK_TAB && (bind<0 || (bind!=keys::Palette && bind!=keys::Library && bind<keys::NewProfile))){HWND next=GetNextDlgTabItem(u.h,m->hwnd,shift);if(next) SetFocus(next);return true;}
    if(bind==keys::SelectAll && (id==Search || id==Name || id==Address || id==Group || id==Key)){u.send(id,EM_SETSEL,0,-1);return true;}
    if(key==VK_RETURN){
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
