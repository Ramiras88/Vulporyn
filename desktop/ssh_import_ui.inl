// Included inside ssh_ui.cpp's anonymous namespace. The manager owns the store
// and remains alive but disabled while this preview is visible.
namespace import_ui {
enum Control { Hosts=4701, Destination, Expand, Bulk, Apply, Back, Status, Dismiss };

constexpr auto safety=L"Без переноса паролей и ключей. Подключения не запускаются.";
constexpr unsigned warning=0xffbf69;
using ssh_import::Row;
using ssh_import::Rows;

Str choose(HWND owner){
    wchar_t opt[2]{};
    if(GetEnvironmentVariable(L"VULPORYN_TEST_IMPORT",opt,2)==1 && opt[0]==L'1' &&
       GetEnvironmentVariable(L"VULPORYN_TEST_DIR",nullptr,0)>1)
        return dataPath(L"import-fixture.conf",false);
    Str path(32768,0);
    OPENFILENAME of{};of.lStructSize=sizeof(of);of.hwndOwner=owner;
    of.lpstrFile=path.data();of.nMaxFile=DWORD(path.size());
    of.lpstrTitle=L"Импорт SSH — OpenSSH, CSV, PuTTY, MobaXterm или Tabby";
    of.lpstrFilter=L"Все файлы\0*.*\0Файлы профилей SSH\0config;sshconfig;*.conf;*.csv;*.reg;*.mxtsessions;*.yaml;*.yml\0";
    of.Flags=OFN_EXPLORER|OFN_FILEMUSTEXIST|OFN_PATHMUSTEXIST|OFN_NOCHANGEDIR|
             OFN_DONTADDTORECENT|OFN_HIDEREADONLY|OFN_NODEREFERENCELINKS;
    if(!GetOpenFileName(&of)) return {};
    path.resize(wcslen(path.c_str()));
    return path;
}

bool localFile(const Str& path){
    if(path.size()<4 || path[1]!=L':' || path[2]!=L'\\' ||
       path.find(L':',2)!=Str::npos || !_wcsicmp(path.c_str()+path.size()-4,L".lnk")) return false;
    UINT drive=GetDriveType(path.substr(0,3).c_str());
    return drive==DRIVE_FIXED || drive==DRIVE_REMOVABLE || drive==DRIVE_RAMDISK || drive==DRIVE_CDROM;
}

LPCWSTR state(const Row& r){
    if(r.allowed) return r.manual?L"Ключ вручную":L"Новый";
    return r.duplicate?L"Уже есть":L"Пропуск";
}

struct Selection {
    int count=0;
    bool available=false,all=true;
    explicit Selection(const Rows& rows){
        for(auto& r:rows) if(r.allowed){
            if(r.checked) ++count;
            if(!r.manual){available=true;all=all && r.checked;}
        }
    }
    void toggleAll(Rows& rows) const {
        // Clear all checks, but never grant consent to a manual row in bulk.
        for(auto& r:rows) if(all || !r.manual) r.checked=!all && r.allowed;
    }
};

struct Dialog;
std::shared_ptr<Dialog> current;
LRESULT CALLBACK hostProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
struct Dialog {
    HWND h{},owner{};
    Rows rows;
    Str filename,error,title=L"Импорт SSH";
    bool expanded=false,closing=false,editedGroup=false,stacked=false;
    int dpi=96, width=528, visibleRows=5;
    static constexpr int top=83, rowHeight=41;
    int split() const {return expanded && !stacked?width*380/710:width-1;}
    int px(int v) const {return MulDiv(v,dpi,96);}
    int listBottom() const {return px(top)+visibleRows*px(rowHeight);}
    int bottom() const {return listBottom()+(stacked?px(90):0);}
    RECT rect(int x,int y,int w,int ht) const {return {px(x),px(y),px(x+w),px(y+ht)};}
    HWND ctl(int id) const {return GetDlgItem(h,id);}
    int selected() const {return int(SendMessage(ctl(Hosts),LB_GETCURSEL,0,0));}
    const Row* row() const {
        int i=selected();return i>=0 && i<int(rows.size())?&rows[i]:nullptr;
    }
    bool fromFile() const {return !rows.empty() && ssh_import::fileGroups(rows.front().format);}
    std::optional<Str> destination() const {
        // Only a list selection is a command. Typed text and existing manager
        // groups with the same spelling are literal group names.
        HWND combo=ctl(Destination);
        if(!editedGroup){
            auto i=SendMessage(combo,CB_GETCURSEL,0,0);
            if(i==0 && fromFile()) return std::nullopt;
            if(i==1) return Str{};
        }
        return rawText(combo);
    }
    HWND child(int id,LPCWSTR cls,LPCWSTR name,DWORD style,HFONT font){
        HWND c=CreateWindowEx(0,cls,name,WS_CHILD|WS_VISIBLE|style,0,0,0,0,h,
                              HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
        SendMessage(c,WM_SETFONT,WPARAM(font),FALSE);
        return c;
    }
    void build(){
        HWND list=child(Hosts,L"LISTBOX",L"Серверы",WS_TABSTOP|LBS_NOTIFY|LBS_HASSTRINGS|
                        LBS_OWNERDRAWFIXED|LBS_NOINTEGRALHEIGHT|WS_VSCROLL,ui->normal);
        SetWindowTheme(list,L"DarkMode_Explorer",nullptr);
        SetWindowSubclass(list,hostProc,1,0);
        SendMessage(list,LB_SETITEMHEIGHT,0,px(rowHeight));
        for(const auto& r:rows){
            Str name=r.name+L"   "+r.address+L"   "+state(r);
            if(SendMessage(list,LB_ADDSTRING,0,LPARAM(name.c_str()))<0){
                SendMessage(list,LB_RESETCONTENT,0,0);rows.clear();error=L"Не удалось показать все профили.";break;
            }
        }
        if(!rows.empty()) SendMessage(list,LB_SETCURSEL,0,0);
        HWND combo=child(Destination,L"COMBOBOX",L"",WS_TABSTOP|CBS_DROPDOWN|CBS_AUTOHSCROLL|
                         CBS_HASSTRINGS|WS_VSCROLL,ui->normal);
        SetWindowTheme(combo,L"DarkMode_CFD",nullptr);
        // Keep one excess unit so a long paste is rejected, not silently saved truncated.
        SendMessage(combo,CB_LIMITTEXT,65,0);
        SendMessage(combo,CB_SETITEMHEIGHT,WPARAM(-1),px(22));
        if(!rows.empty()){
            LPCWSTR initial=fromFile()?L"Из файла":ssh_import::formats[rows.front().format];
            if(SendMessage(combo,CB_ADDSTRING,0,LPARAM(initial))!=0 ||
               SendMessage(combo,CB_ADDSTRING,0,LPARAM(L"Без группы"))!=1 ||
               SendMessage(combo,CB_SETCURSEL,0,0)!=0){
                SendMessage(list,LB_RESETCONTENT,0,0);rows.clear();error=L"Не удалось загрузить группы.";
            }else for(const auto& group:ui->groups) if(group.size()<=64 && (fromFile() || group!=initial))
                SendMessage(combo,CB_ADDSTRING,0,LPARAM(group.c_str()));
        }
        EnableWindow(combo,!rows.empty());
        auto button=[&](int id,LPCWSTR name){
            HWND c=child(id,L"BUTTON",name,BS_OWNERDRAW|WS_TABSTOP,ui->normal);
            SetWindowSubclass(c,controlProc,2,DWORD_PTR(ui->normal));
        };
        button(Expand,L"Подробно");button(Bulk,L"Выбрать новые");
        button(Back,L"Отмена");button(Apply,L"Добавить");button(Dismiss,L"Закрыть");
        child(Status,L"STATIC",L"",SS_LEFT|SS_NOPREFIX,ui->captionFont);
        layout();refresh();
    }
    void layout(){
        RECT r{};GetWindowRect(owner,&r);
        MONITORINFO mi{sizeof(mi)};GetMonitorInfo(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&mi);
        auto a=mi.rcWork;
        width=std::clamp(MulDiv(a.right-a.left,96,dpi),340,expanded?710:528);
        stacked=expanded && width<630;
        int w=width, wrap=w<476?36:0;
        visibleRows=5;
        while(stacked && visibleRows>1 && bottom()+px(91+wrap)>a.bottom-a.top) --visibleRows;
        int ht=bottom()+px(91+wrap);
        int x=std::clamp<int>((r.left+r.right-px(w))/2,a.left,std::max<int>(a.left,a.right-px(w)));
        int y=std::clamp<int>((r.top+r.bottom-ht)/2,a.top,std::max<int>(a.top,a.bottom-ht));
        SetWindowPos(h,nullptr,x,y,px(w),ht,SWP_NOACTIVATE|SWP_NOZORDER);
        int corner=2;DwmSetWindowAttribute(h,33,&corner,sizeof(corner));
        MoveWindow(ctl(Dismiss),px(w-42),px(7),px(30),px(30),FALSE);
        MoveWindow(ctl(Destination),px(w-158),px(44),px(144),px(215),FALSE);
        HWND list=ctl(Hosts);
        int first=int(SendMessage(list,LB_GETTOPINDEX,0,0));
        MoveWindow(list,px(1),px(top),px(split())-px(1),listBottom()-px(top),FALSE);
        if(int i=selected();i>=0) first=std::clamp(first,i-visibleRows+1,i);
        if(first>=0) SendMessage(list,LB_SETTOPINDEX,first,0);
        MoveWindow(ctl(Status),px(14),bottom()+px(7),px(w-28),px(36),FALSE);
        auto button=[&](int id,int left,int len,int offset=0){MoveWindow(ctl(id),px(left),bottom()+px(46+offset),px(len),px(32),FALSE);};
        button(Bulk,10,126);button(Expand,142,102);button(Back,w-228,82,wrap);button(Apply,w-140,126,wrap);
        SetWindowText(ctl(Expand),expanded?L"Компактно":L"Подробно");
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ERASE|RDW_ALLCHILDREN);
    }
    void refresh(){
        Selection s(rows);
        SetWindowText(ctl(Bulk),s.all && s.count?L"Снять все":L"Выбрать новые");
        EnableWindow(ctl(Bulk),s.available || s.count);
        SetWindowText(ctl(Apply),(L"Добавить ("+std::to_wstring(s.count)+L")").c_str());
        EnableWindow(ctl(Apply),s.count>0 && ui->db.readable);
        auto r=row();
        Str status=safety;
        if(!error.empty()) status=error;
        else if(rows.empty()) status=L"В файле нет профилей для импорта.";
        else if(r && (!r->allowed || r->manual)) status=r->reason;
        SetWindowText(ctl(Status),status.c_str());
        InvalidateRect(ctl(Hosts),nullptr,FALSE);InvalidateRect(h,nullptr,FALSE);
    }
    void toggle(int i){
        if(i<0 || i>=int(rows.size())) return;
        if(rows[i].allowed) rows[i].checked=!rows[i].checked;
        error.clear();refresh();
    }
    bool pendingClose=false, committed=false;
    void requestClose(){
        // BN_CLICKED is synchronous: the button still owns its click stack.
        // Let it return before destroying the dialog and all its children.
        pendingClose=PostMessage(h,WM_CLOSE,0,0)!=FALSE;
        if(!pendingClose) SetWindowText(ctl(Status),committed?
            L"Сохранено. Нажмите Esc, чтобы закрыть окно.":L"Нажмите Esc, чтобы закрыть окно.");
    }
    void finish(){
        if(closing) return;
        closing=true;
        EnableWindow(owner,TRUE);
        DestroyWindow(h);
        if(!ui || ui->h!=owner) return;
        if(committed) ui->refreshAfterImport();
        ui->importing=false;
        SetActiveWindow(owner);
        SetFocus(ui->ctl(Import)); // Never leave an imported host as the Enter target.
    }
    void command(int id,int code){
        if(closing || pendingClose || !ctl(Status)) return;
        if(committed){if(code==BN_CLICKED) requestClose();return;}
        if(id==Hosts && code==LBN_SELCHANGE){error.clear();refresh();return;}
        if(id==Destination && (code==CBN_EDITCHANGE || code==CBN_SELENDOK || code==CBN_SELCHANGE)){
            editedGroup=code==CBN_EDITCHANGE;
            error.clear();refresh();return;
        }
        if(code!=BN_CLICKED) return;
        switch(id){
        case Back:case Dismiss:requestClose();return;
        case Expand:expanded=!expanded;layout();return;
        case Bulk:Selection(rows).toggleAll(rows);error.clear();refresh();return;
        case Apply:{
            if(!IsWindowEnabled(ctl(Apply))) return;
            if(ssh_import::commit(ui->db,rows,destination(),error)){committed=true;requestClose();return;}
            refresh();return;
        }
        }
    }
    void paint(HDC dc){
        int w=width;RECT client{};GetClientRect(h,&client);box(dc,client,panel,line);
        label(dc,rect(14,7,w-62,31),title,ui->heading);
        label(dc,rect(14,43,20,29),L"\uE8A5",ui->symbol,muted);
        label(dc,rect(39,43,w-268,29),filename,ui->normal);
        label(dc,rect(w-222,43,56,29),L"Группа",ui->normal,muted,DT_RIGHT);
        box(dc,{px(1),px(top)-1,px(w-1),px(top)},line,line);
        box(dc,{px(1),bottom(),px(w-1),bottom()+1},line,line);
        if(!expanded) return;
        auto r=row();if(!r) return;
        Str group=destination().value_or(r->group);
        if(group.empty()) group=L"Без группы";
        if(!r->allowed) group=L"Не добавляется";
        if(stacked){
            // The status control below already carries the full exclusion reason.
            int y=listBottom();
            box(dc,{px(1),y,px(w-1),y+1},line,line);
            label(dc,{px(14),y+px(5),px(w-14),y+px(32)},r->name,ui->heading);
            label(dc,{px(14),y+px(32),px(w-14),y+px(56)},r->address.empty()?L"—":r->address,ui->normal);
            label(dc,{px(14),y+px(56),px(w-14),y+px(81)},r->allowed?L"Группа: "+group:group,ui->normal,muted);
            return;
        }
        box(dc,{px(split()),px(top),px(split())+1,bottom()},line,line);
        int left=split()+16,len=w-left-16;
        label(dc,rect(left,96,len,24),r->name,ui->heading);
        label(dc,rect(left,128,len,18),L"Подключение",ui->captionFont,muted);
        label(dc,rect(left,145,len,22),r->address.empty()?L"—":r->address,ui->normal);
        label(dc,rect(left,174,len,18),r->allowed?L"Группа":L"Импорт",ui->captionFont,muted);
        label(dc,rect(left,191,len,22),group,ui->normal);
        RECT reason=rect(left,222,len,62);
        auto prev=SelectObject(dc,ui->normal);
        SetTextColor(dc,rgb(r->duplicate?muted:r->reason.empty()?ink:warning));
        DrawText(dc,r->reason.empty()?L"Будут добавлены имя, адрес, логин и порт.":r->reason.c_str(),-1,&reason,
                 DT_WORDBREAK|DT_NOPREFIX|DT_END_ELLIPSIS);
        SelectObject(dc,prev);
    }
    void draw(DRAWITEMSTRUCT& d){
        RECT r=d.rcItem;HDC dc=d.hDC;int id=d.CtlID;
        bool focus=d.itemState&ODS_FOCUS;
        if(id==Hosts){
            if(d.itemID>=rows.size()) return;
            auto& host=rows[d.itemID];
            unsigned bg=d.itemState&ODS_SELECTED?active:0x121928;
            box(dc,r,bg,focus?jade:bg);
            if(!focus) box(dc,{r.left,r.bottom-1,r.right,r.bottom},0x243043,0x243043);
            int y=(r.top+r.bottom)/2;
            RECT mark{px(12),y-px(8),px(28),y+px(8)};
            box(dc,mark,host.checked?jade:host.allowed?field:0x303743,host.checked?jade:host.allowed?muted:line,px(4));
            if(host.checked) label(dc,mark,L"\uE73E",ui->symbol,field,DT_CENTER);
            RECT name=r;name.left=px(38);name.right=expanded?r.right-px(100):px(143);
            label(dc,name,host.name,ui->normal);
            if(!expanded) label(dc,{px(149),r.top,r.right-px(100),r.bottom},host.address,ui->normal,0xbfd2ea);
            unsigned color=host.allowed && !host.manual?jade:host.duplicate?muted:warning;
            label(dc,{r.right-px(96),r.top,r.right-px(12),r.bottom},state(host),ui->captionFont,color,DT_RIGHT);
            return;
        }
        bool hot=GetProp(d.hwndItem,L"JadeHover") || (d.itemState&ODS_SELECTED);
        bool disabled=d.itemState&ODS_DISABLED;
        unsigned bg=disabled?0x222d40:id==Apply?(hot?0x8df1cb:jade):hot?0x29364b:panel;
        unsigned fg=disabled?muted:id==Apply?field:id==Bulk?jade:id==Dismiss?muted:ink;
        box(dc,r,panel,panel);box(dc,r,bg,focus?jade:bg,px(8));
        label(dc,r,id==Dismiss?L"\uE711":text(d.hwndItem),id==Dismiss?ui->symbol:ui->normal,fg,DT_CENTER);
    }
};

LRESULT CALLBACK hostProc(HWND h,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR,DWORD_PTR){
    auto p=current;
    if(!p || p->closing || p->pendingClose || p->committed) return DefSubclassProc(h,msg,wp,lp);
    if(msg==WM_LBUTTONDBLCLK) return 0;
    if(msg==WM_LBUTTONDOWN){
        LRESULT hit=SendMessage(h,LB_ITEMFROMPOINT,0,lp);int i=LOWORD(hit);RECT r{};
        if(HIWORD(hit) || SendMessage(h,LB_GETITEMRECT,i,LPARAM(&r))==LB_ERR ||
           !PtInRect(&r,{GET_X_LPARAM(lp),GET_Y_LPARAM(lp)})) return 0;
        SetFocus(h);SendMessage(h,LB_SETCURSEL,i,0);
        if(GET_X_LPARAM(lp)<p->px(36)) p->toggle(i);
        else p->command(Hosts,LBN_SELCHANGE);
        return 0;
    }
    if(msg==WM_KEYDOWN && wp==VK_SPACE){if(!(lp&(1L<<30))) p->toggle(p->selected());return 0;}
    if(msg==WM_CHAR && wp==L' ') return 0;
    return DefSubclassProc(h,msg,wp,lp);
}

LRESULT CALLBACK dialogProc(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    auto p=current;
    if(!p || h!=p->h) return DefWindowProc(h,msg,wp,lp);
    switch(msg){
    case WM_ERASEBKGND:return 1;
    case WM_PAINT:{PAINTSTRUCT ps{};HDC dc=BeginPaint(h,&ps);p->paint(dc);EndPaint(h,&ps);return 0;}
    case WM_CTLCOLORSTATIC:case WM_CTLCOLOREDIT:case WM_CTLCOLORLISTBOX:{
        bool status=HWND(lp)==p->ctl(Status);
        auto dc=HDC(wp);SetTextColor(dc,rgb(status && !p->error.empty()?red:ink));
        SetBkColor(dc,rgb(status?panel:field));SetDCBrushColor(dc,rgb(status?panel:field));
        return LRESULT(GetStockObject(DC_BRUSH));
    }
    case WM_MEASUREITEM:reinterpret_cast<MEASUREITEMSTRUCT*>(lp)->itemHeight=p->px(Dialog::rowHeight);return TRUE;
    case WM_DRAWITEM:p->draw(*reinterpret_cast<DRAWITEMSTRUCT*>(lp));return TRUE;
    case WM_COMMAND:p->command(LOWORD(wp),HIWORD(wp));return 0;
    case WM_CLOSE:p->finish();return 0;
    case WM_NCDESTROY:p->closing=true;p->h=nullptr;current.reset();break;
    }
    return DefWindowProc(h,msg,wp,lp);
}

bool filter(MSG& m){
    if(m.message<WM_KEYFIRST || m.message>WM_KEYLAST) return false;
    auto p=current;
    if(!p || !p->h || (m.hwnd!=p->h && !IsChild(p->h,m.hwnd)))
        return m.hwnd==ui->h || IsChild(ui->h,m.hwnd) || m.hwnd==ui->owner;
    if(m.message!=WM_KEYDOWN && m.message!=WM_SYSKEYDOWN) return false;
    if(p->pendingClose) return true;
    HWND combo=p->ctl(Destination);
    bool editing=m.hwnd==combo || IsChild(combo,m.hwnd);
    if(m.wParam==VK_RETURN) return true;
    if(m.wParam==VK_ESCAPE){if(!(m.lParam&(1L<<30))) p->finish();return true;}
    if(m.wParam==VK_TAB){
        if(editing) SendMessage(combo,CB_SHOWDROPDOWN,FALSE,0);
        HWND next=GetNextDlgTabItem(p->h,editing?combo:m.hwnd,GetKeyState(VK_SHIFT)<0);
        if(next) SetFocus(next);
        return true;
    }
    if(editing && m.wParam=='A' && GetKeyState(VK_CONTROL)<0){
        SendMessage(combo,CB_SETEDITSEL,0,MAKELPARAM(0,-1));return true;
    }
    return !editing && m.wParam==VK_SPACE && (m.lParam&(1L<<30));
}
} // namespace import_ui

void UI::openImport(){
    using namespace import_ui;
    importing=true;
    HWND manager=h;
    Str path=choose(manager);
    // The common file dialog pumps messages, including application shutdown.
    if(ui!=this || ui->h!=manager) return;
    if(path.empty()){importing=false;SetFocus(ctl(Import));return;}
    auto p=std::make_shared<Dialog>();
    p->owner=manager;p->dpi=dpi;p->filename=path.substr(path.find_last_of(L"\\/")+1);
    if(!localFile(path)) p->error=L"Выберите локальный файл конфигурации, а не ярлык или сетевой путь.";
    else if(!db.readable) p->error=L"Не удалось прочитать профили SSH. Откройте менеджер заново.";
    else if(!ssh_import::preview(path,db.items,p->rows,p->error)) p->rows.clear();
    if(!p->rows.empty()) p->title=Str(L"Импорт из ")+ssh_import::formats[p->rows.front().format];
    for(auto& row:p->rows) if(!row.allowed || row.manual) row.checked=false;
    WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=dialogProc;
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);wc.lpszClassName=L"VulporynSSHImport";wc.style=CS_DROPSHADOW;
    if(RegisterClass(&wc) || GetLastError()==ERROR_CLASS_ALREADY_EXISTS)
        p->h=CreateWindowEx(WS_EX_TOOLWINDOW,wc.lpszClassName,p->title.c_str(),WS_POPUP|WS_CLIPCHILDREN,
                            0,0,0,0,manager,nullptr,wc.hInstance,nullptr);
    if(!p->h){importing=false;SetFocus(ctl(Import));return;}
    current=p;p->build();
    EnableWindow(manager,FALSE);
    ShowWindow(p->h,SW_SHOW);SetActiveWindow(p->h);
    SetFocus(p->ctl(p->rows.empty()?Back:Hosts));
}
