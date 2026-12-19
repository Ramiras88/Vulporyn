// Included inside files_ui.cpp's anonymous namespace. The editor owns its
// original session guard, never a pointer into the current list or a tab index.
namespace fileedit {
constexpr wchar_t name[]=L"VulporynRemoteEdit";
enum { Body=4701,Save,Back,Note,Delta,Heading,Legend };
constexpr auto amber=RGB(255,201,146);
struct Editor;
std::unique_ptr<Editor> active;
LRESULT CALLBACK procedure(HWND,UINT,WPARAM,LPARAM);
struct Editor {
    Server server;
    Str folder,path;
    HWND h{},owner{};
    HFONT font{},mono{};
    HBRUSH bg=CreateSolidBrush(panel),paper=CreateSolidBrush(field);
    UINT dpi=96;
    ULONGLONG allowCopy=0;
    std::thread worker;
    std::atomic<bool> stop{false},done{false};
    bool loaded=false,conflict=false,busy=false,question=false,rich=false,failed=false;
    int mode=0,result=2;
    wchar_t error[2048]{};
    std::string original,draft,received;
    edittext::Format format;
    ~Editor(){
        stop=true;if(worker.joinable())worker.join();
        DeleteObject(font);DeleteObject(mono);DeleteObject(bg);DeleteObject(paper);
    }
    HWND c(int id)const{return GetDlgItem(h,id);}
    int px(int v)const{return MulDiv(v,dpi,96);}
    void note(const Str& s){SetWindowText(c(Note),s.c_str());}
    void title(){SetWindowText(c(Heading),(server->endpoint()+L"   ·   "+path).c_str());}
    bool live()const{return server->target.guard && server->live();}
    void layout(){
        if(!c(Legend))return;
        RECT r{};GetClientRect(h,&r);int pad=px(14),w=r.right-2*pad,y=r.bottom-px(46);
        MoveWindow(c(Heading),pad,0,w,px(36),TRUE);
        MoveWindow(c(Note),pad,px(36),w,px(42),TRUE);
        MoveWindow(c(Legend),pad,px(78),w,px(24),TRUE);
        for(int id:{Body,Delta}){
            int top=px(id==Delta?106:80);
            MoveWindow(c(id),pad,top,w,y-top-px(12),TRUE);
        }
        MoveWindow(c(Back),pad,y,px(127),px(32),TRUE);
        MoveWindow(c(Save),r.right-pad-px(180),y,px(180),px(32),TRUE);
    }
    bool create(){
        auto make=[&](int id,const wchar_t* type,DWORD style,const wchar_t* label=L""){
            auto child=CreateWindowExW(0,type,label,WS_CHILD|style,0,0,1,1,h,HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
            if(child)SendMessage(child,WM_SETFONT,WPARAM(id==Body||id==Delta?mono:font),FALSE);
            return child;
        };
        auto face=[&](int size,const wchar_t* family){return CreateFontW(-px(size),0,0,0,FW_NORMAL,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,family);};
        font=face(14,L"Segoe UI");mono=face(16,L"Consolas");
        DWORD style=WS_TABSTOP|ES_MULTILINE|ES_WANTRETURN|ES_AUTOHSCROLL|WS_HSCROLL|ES_AUTOVSCROLL|WS_VSCROLL;
        if(!make(Heading,L"STATIC",WS_VISIBLE|SS_CENTERIMAGE|SS_PATHELLIPSIS|SS_NOPREFIX) ||
           !make(Note,L"STATIC",WS_VISIBLE|SS_NOPREFIX) || !make(Body,L"EDIT",style|WS_VISIBLE|WS_DISABLED) ||
           !make(Back,L"BUTTON",WS_VISIBLE|WS_TABSTOP|BS_OWNERDRAW,L"Закрыть") ||
           !make(Save,L"BUTTON",WS_VISIBLE|WS_TABSTOP|BS_OWNERDRAW|WS_DISABLED,L"Сохранить") ||
           !make(Legend,L"STATIC",SS_OWNERDRAW))return false;
        // Generated lines start with numbers or our own headings, never an RTF header.
        static HMODULE library=LoadLibraryExW(L"msftedit.dll",nullptr,LOAD_LIBRARY_SEARCH_SYSTEM32);
        rich=library && make(Delta,L"RICHEDIT50W",style|ES_READONLY);
        if(rich){SendMessage(c(Delta),EM_SETBKGNDCOLOR,0,field);}
        else if(!make(Delta,L"EDIT",style|ES_READONLY))return false;
        for(int id:{Body,Delta}){
            SendMessage(c(id),EM_SETLIMITTEXT,2*edittext::limit+2,0);
            SendMessage(c(id),EM_SETMARGINS,EC_LEFTMARGIN|EC_RIGHTMARGIN,MAKELPARAM(px(9),px(9)));
            SetWindowTheme(c(id),L"DarkMode_Explorer",nullptr);
        }
        BOOL dark=TRUE;DwmSetWindowAttribute(h,20,&dark,sizeof(dark));
        title();layout();return SetTimer(h,1,75,nullptr)!=0;
    }
    void display(bool compare){
        conflict=compare;
        ShowWindow(c(Body),compare?SW_HIDE:SW_SHOW);
        ShowWindow(c(Delta),compare?SW_SHOW:SW_HIDE);
        ShowWindow(c(Legend),compare?SW_SHOW:SW_HIDE);
        SetWindowText(c(Back),compare?L"К правкам":L"Закрыть");
        SetWindowText(c(Save),compare?L"Сохранить копию":L"Сохранить");
        EnableWindow(c(Save),loaded && !busy && live() && !server->locked() && (!compare || !allowCopy));
        if(loaded && GetActiveWindow()==h)SetFocus(c(compare?Delta:Body));
    }
    void changes(){
        Str current,d;edittext::Format other;
        if(!edittext::decode(received,current,other))d=L"Серверная версия не является поддерживаемым текстом UTF-8.";
        else{
            d=edittext::diff(current,text(c(Body)));
            if(format.bom!=other.bom || format.crlf!=other.crlf)d=L"Отличается формат файла (BOM или переводы строк).\r\n"+d;
            if(d.empty())d=L"Текст совпадает с вашим вариантом, но изменился с момента открытия.";
        }
        auto box=c(Delta);SendMessage(box,WM_SETREDRAW,FALSE,0);
        SetWindowText(box,d.c_str());
        if(rich){
            // RichEdit stores one character per line break, unlike standard EDIT.
            int pos=0;
            for(auto row:edittext::lines(d)){
                auto mark=row.find(L"  ");auto sign=mark!=row.npos && mark+2<row.size()?row[mark+2]:L' ';
                CHARFORMAT2W fmt{};fmt.cbSize=sizeof(fmt);fmt.dwMask=CFM_COLOR;
                fmt.crTextColor=sign==L'+'?jade:sign==L'−'?amber:ink;
                SendMessage(box,EM_SETSEL,pos,pos+row.size());
                SendMessage(box,EM_SETCHARFORMAT,SCF_SELECTION,LPARAM(&fmt));pos+=int(row.size())+1;
            }
        }
        SendMessage(box,EM_SETSEL,0,0);SendMessage(box,EM_SCROLLCARET,0,0);
        SendMessage(box,WM_SETREDRAW,TRUE,0);InvalidateRect(box,nullptr,TRUE);
        // The second half of a double click on Save must not create a copy.
        allowCopy=GetTickCount64()+GetDoubleClickTime();
        note(L"Файл изменился на сервере. Оригинал не перезаписан.\nКопия сохранится рядом с ним с суффиксом .mine.");display(true);
    }
    static bool cancelled(void* data){auto& e=*static_cast<Editor*>(data);return e.stop || !e.live();}
    static void receive(void* data,const char* bytes,int n) noexcept {
        auto& e=*static_cast<Editor*>(data);
        if(n<0 || (n && !bytes) || e.received.size()+n>edittext::limit){e.failed=true;return;}
        try{if(n)e.received.append(bytes,n);}catch(...){e.failed=true;}
    }
    void run() noexcept {
        try{
            auto a=argvOf(server->target.args),env=argvOf(server->target.env);
            if(!a.empty() && live())result=edit_run(a.data(),int(a.size()),env.data(),int(env.size()),server->target.guard,
                path.c_str(),mode,original.data(),int(original.size()),draft.data(),int(draft.size()),this,cancelled,receive,error,int(_countof(error)));
        }catch(...){result=2;}
        done=true;
    }
    void begin(int op){
        if(busy || question || (op && !loaded) || (op==2 && allowCopy))return;
        if(server->locked()){note(files::readOnly);return;}
        if(!live()){note(L"Сеанс SSH закрыт. Подключение не заменено.");return;}
        if(op){
            if(!edittext::encode(text(c(Body)),format,draft)){
                note(L"Проверьте символы и размер: нужен UTF-8 до 1 МиБ.");return;
            }
            if(op==1 && draft==original){note(L"Нет изменений.");return;}
        }
        mode=op;result=2;received.clear();failed=false;done=false;error[0]=0;
        try{worker=std::thread([this]{run();});}catch(...){note(L"Операция недоступна.");return;}
        busy=true;EnableWindow(c(Save),FALSE);EnableWindow(c(Back),FALSE);
        SendMessage(c(Body),EM_SETREADONLY,TRUE,0);
        note(!op?L"Читаем файл…":op==1?L"Сверяем оригинал с сервером…":L"Сохраняем отдельную копию…");
    }
    void tick(){
        if(!busy){
            if(allowCopy && GetTickCount64()>=allowCopy){
                allowCopy=0;
                if(conflict && live() && !server->locked())EnableWindow(c(Save),TRUE);
            }
            if(loaded && !live() && IsWindowEnabled(c(Save))){
                EnableWindow(c(Save),FALSE);note(L"Сеанс SSH закрыт. Текст остался в редакторе. Скопируйте его перед закрытием.");
            }
            return;
        }
        if(!done)return;
        worker.join();busy=false;EnableWindow(c(Back),TRUE);
        SendMessage(c(Body),EM_SETREADONLY,FALSE,0);
        if(mode==1 && result==3){changes();return;}
        if(result || failed){
            note(*error?error:L"Операция не завершена. Проверьте соединение и файл на сервере.");
            display(conflict);return;
        }
        if(!mode){
            Str decoded;
            if(!edittext::decode(received,decoded,format) || !SetWindowText(c(Body),decoded.c_str()) || text(c(Body))!=decoded){
                note(L"Открывается только текст UTF-8 до 1 МиБ без смешанных переводов строк.");return;
            }
            loaded=true;original=std::move(received);EnableWindow(c(Body),TRUE);
            note(Str(L"UTF-8")+(format.bom?L" BOM":L"")+(format.crlf?L" · CRLF":L" · LF")+L"     Ctrl+S — сохранить");
        }else{
            original=std::move(draft);
            if(mode==2){path+=L".mine";title();note(L"Копия сохранена. Теперь вы редактируете копию.");}
            else note(L"Сохранено на сервере.");
            if(live())refreshDestination(server,folder);
        }
        display(false);
    }
    void close(){
        if(question)return;
        if(busy){note(L"Дождитесь окончания операции.");return;}
        std::string bytes;
        if(loaded && (!edittext::encode(text(c(Body)),format,bytes) || bytes!=original)){
            question=true;
            int choice=MessageBoxW(h,L"Закрыть редактор и потерять несохранённые правки?",L"Правки SFTP",MB_ICONWARNING|MB_YESNO|MB_DEFBUTTON2);
            question=false;if(choice!=IDYES)return;
        }
        DestroyWindow(h);
    }
};
LRESULT CALLBACK procedure(HWND h,UINT m,WPARAM w,LPARAM l){
    if(m==WM_NCCREATE)active->h=h;
    if(!active || active->h!=h)return DefWindowProc(h,m,w,l);
    auto& e=*active;
    switch(m){
    case WM_ERASEBKGND:{RECT r{};GetClientRect(h,&r);fill(HDC(w),r,panel);return TRUE;}
    case WM_TIMER:e.tick();return 0;
    case WM_SIZE:e.layout();return 0;
    case WM_GETMINMAXINFO:reinterpret_cast<MINMAXINFO*>(l)->ptMinTrackSize={e.px(400),e.px(295)};return 0;
    case WM_CTLCOLOREDIT:case WM_CTLCOLORSTATIC:{
        HDC dc=HDC(w);int id=GetDlgCtrlID(HWND(l));bool code=id==Body||id==Delta;
        SetTextColor(dc,id==Note?(e.conflict?amber:muted):ink);SetBkColor(dc,code?field:panel);return LRESULT(code?e.paper:e.bg);
    }
    case WM_DRAWITEM:{
        auto& d=*reinterpret_cast<DRAWITEMSTRUCT*>(l);auto r=d.rcItem;
        auto old=SelectObject(d.hDC,e.font);bool primary=w==Save && !(d.itemState&ODS_DISABLED);
        fill(d.hDC,r,w==Legend?panel:d.itemState&ODS_SELECTED?selected:primary?jade:line);
        if(w==Legend){label(d.hDC,r,L"−  На сервере",amber);r.left+=e.px(147);label(d.hDC,r,L"+  Ваш вариант",jade);}
        else label(d.hDC,r,text(d.hwndItem),d.itemState&ODS_DISABLED?muted:primary && !(d.itemState&ODS_SELECTED)?field:ink,DT_CENTER);
        if(d.itemState&ODS_FOCUS){InflateRect(&r,-3,-3);DrawFocusRect(d.hDC,&r);}SelectObject(d.hDC,old);return TRUE;
    }
    case WM_COMMAND:
        if(LOWORD(w)==Save && HIWORD(w)==BN_CLICKED)e.begin(e.conflict?2:1);
        if(LOWORD(w)==Back && HIWORD(w)==BN_CLICKED){
            if(!e.busy && e.conflict){e.display(false);e.note(L"Ваш черновик. При сохранении снова проверим исходную версию.");}
            else e.close();
        }
        if(LOWORD(w)==Body && HIWORD(w)==EN_CHANGE && e.loaded && !e.busy && e.live())e.note(L"Черновик   ·   Ctrl+S — сохранить");
        return 0;
    case WM_CLOSE:e.close();return 0;
    case WM_NCDESTROY:KillTimer(h,1);active.reset();break;
    }
    return DefWindowProc(h,m,w,l);
}
bool focus(){
    if(!active)return false;
    auto h=active->h;if(IsIconic(h))ShowWindow(h,SW_RESTORE);
    SetActiveWindow(h);SetWindowPos(h,HWND_TOP,0,0,0,0,SWP_NOMOVE|SWP_NOSIZE);return true;
}
void open(UI& u,int side,int index){
    if(u.job || u.modal || u.drag || u.picker || (side && !u.twin) || focus())return;
    auto& pane=u.panes[side];
    if(u.blocked(pane.server))return;
    files::Pending pending(u.tab(),pane.server->target.tab);
    if(!pane.live() || !pane.server->target.guard || pane.cwd.empty() || text(u.path(side))!=pane.cwd ||
       index<0 || size_t(index)>=pane.rows.size() || pane.rows[index].kind){u.status(L"Выберите обычный файл в открытой папке SSH");return;}
    auto& row=pane.rows[index];if(row.size>edittext::limit){u.status(L"Редактор: до 1 МиБ");return;}
    WNDCLASSW wc{};wc.lpfnWndProc=procedure;wc.hInstance=GetModuleHandle(nullptr);wc.hCursor=LoadCursor(nullptr,IDC_ARROW);
    wc.lpszClassName=name;
    if(!RegisterClass(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS)return;
    active=std::make_unique<Editor>();auto& e=*active;
    e.owner=u.owner;e.server=pane.server;e.path=UI::join(pane.cwd,row.name);e.folder=pane.cwd;e.dpi=u.dpi;
    RECT r{};GetWindowRect(u.owner,&r);MONITORINFO mi{sizeof(mi)};GetMonitorInfo(MonitorFromWindow(u.owner,MONITOR_DEFAULTTONEAREST),&mi);
    auto& a=mi.rcWork;int w=std::min<int>(e.px(570),a.right-a.left),height=std::min<int>(e.px(428),a.bottom-a.top);
    int x=std::clamp<LONG>((r.left+r.right-w)/2,a.left,a.right-w),y=std::clamp<LONG>((r.top+r.bottom-height)/2,a.top,a.bottom-height);
    auto h=CreateWindowExW(WS_EX_CONTROLPARENT,name,L"Редактор SFTP",WS_POPUP|WS_CAPTION|WS_SYSMENU|WS_THICKFRAME|WS_MAXIMIZEBOX|WS_CLIPCHILDREN,
        x,y,w,height,u.owner,nullptr,wc.hInstance,nullptr);
    if(!h){active.reset();return;}
    if(!e.create()){DestroyWindow(h);return;}
    ShowWindow(h,SW_SHOW);e.begin(0);
}
bool filter(MSG* m){
    if(!active || GetAncestor(m->hwnd,GA_ROOT)!=active->h)return false;
    auto& e=*active;int id=GetDlgCtrlID(m->hwnd);
    if(m->wParam==VK_ESCAPE){if(!(m->lParam&(1L<<30)))PostMessage(e.h,WM_COMMAND,Back,0);return true;}
    if(GetKeyState(VK_CONTROL)<0 && m->wParam=='S'){
        if(!e.conflict && !(m->lParam&(1L<<30)))e.begin(1);return true;
    }
    if(GetKeyState(VK_CONTROL)<0 && m->wParam=='A' && (id==Body || id==Delta)){SendMessage(m->hwnd,EM_SETSEL,0,-1);return true;}
    if(m->wParam==VK_TAB && (id!=Body || GetKeyState(VK_CONTROL)<0 || GetKeyState(VK_SHIFT)<0)){
        SetFocus(GetNextDlgTabItem(e.h,m->hwnd,GetKeyState(VK_SHIFT)<0));return true;
    }
    if(m->wParam==VK_RETURN && (id==Back || id==Save)){
        if(!(m->lParam&(1L<<30)))SendMessage(m->hwnd,BM_CLICK,0,0);return true;
    }
    return false;
}
} // namespace fileedit
