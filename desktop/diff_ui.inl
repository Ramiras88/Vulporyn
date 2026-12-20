// Included in files_ui.cpp. One on-demand dock, not a second file manager.
namespace filediff {
constexpr wchar_t name[]=L"VulporynDiff";
enum {Source=4801,PathBox,Start,StatusLine,View,Compact,Pair,Previous,Next,Exit,BrowseFile,First,Second,Return};
constexpr auto amber=RGB(255,201,146);
struct Dock;
std::shared_ptr<Dock> active;
LRESULT CALLBACK procedure(HWND,UINT,WPARAM,LPARAM);
LRESULT CALLBACK listProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);

// A single virtual list is the scroll authority for both columns. Store ranges
// into the immutable comparison, never copies of the displayed lines.
struct Span {int start=0,len=0;};
struct Visual {int index,fold;Span a,b;bool left,right;};
struct Dock {
    HWND h{},owner{},origin{};
    int side=0,dpi=96,chosen=0,wrapWidth=0;
    HFONT font{},mono{};
    HBRUSH bg=CreateSolidBrush(panel),paper=CreateSolidBrush(field);
    Server anchor;
    std::vector<Server> servers;
    ReadPair job;
    std::thread worker;
    bool busy=false,closing=false,picking=false,viewer=false,pair=false,ready=false;
    std::vector<bool> expanded;
    std::vector<Visual> rows;
    std::vector<int> groups;
    ~Dock(){
        job.stop=true;if(worker.joinable())worker.join();
        DeleteObject(font);DeleteObject(mono);DeleteObject(bg);DeleteObject(paper);
    }
    HWND c(int id)const{return GetDlgItem(h,id);}
    int px(int n)const{return MulDiv(n,dpi,96);}
    void note(const Str& s){SetWindowText(c(StatusLine),s.c_str());}
    bool uses(const Tab* t)const{
        return anchor->target.tab==t || job.left->target.tab==t || (job.right && job.right->target.tab==t);
    }
    bool live()const{
        return anchor->live() && job.left->live() && (!job.right || job.right->live());
    }
    void fonts(){
        auto face=[&](const wchar_t* family){return CreateFontW(-px(14),0,0,0,FW_NORMAL,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,family);};
        auto prev=font,code=mono;font=face(L"Segoe UI");mono=face(L"Consolas");
        for(int i=Source;i<=Return;i++)SendMessage(c(i),WM_SETFONT,WPARAM(i==View?mono:font),TRUE);
        SendMessage(c(View),LB_SETITEMHEIGHT,0,px(23));DeleteObject(prev);DeleteObject(code);
        wrapWidth=0;
    }
    bool create(){
        auto make=[&](int id,const wchar_t* type,DWORD style,const wchar_t* caption=L""){
            auto w=CreateWindowExW(0,type,caption,WS_CHILD|style,0,0,1,1,h,HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
            if(w)SetWindowTheme(w,L"DarkMode_Explorer",nullptr);
            return w!=nullptr;
        };
        auto button=[&](int id,const wchar_t* caption){return make(id,L"BUTTON",BS_OWNERDRAW|WS_TABSTOP,caption);};
        DWORD lineStyle=SS_NOPREFIX|SS_CENTERIMAGE|SS_PATHELLIPSIS;
        if(!make(First,L"STATIC",lineStyle) || !make(Second,L"STATIC",lineStyle) ||
           !make(Source,L"COMBOBOX",CBS_DROPDOWNLIST|WS_VSCROLL|WS_TABSTOP) ||
           !make(PathBox,L"EDIT",ES_AUTOHSCROLL|WS_TABSTOP|WS_BORDER) ||
           !button(BrowseFile,L"Обзор…") || !button(Start,L"Сравнить") ||
           !button(Compact,L"А · Отличия") || !button(Pair,L"Б · Рядом") ||
           !button(Previous,L"↑") || !button(Next,L"↓") || !button(Return,L"Другой файл") ||
           !button(Exit,L"Закрыть") || !make(StatusLine,L"STATIC",SS_NOPREFIX|SS_CENTERIMAGE|SS_ENDELLIPSIS) ||
           !make(View,L"LISTBOX",WS_TABSTOP|WS_VSCROLL|LBS_NOTIFY|LBS_NODATA|LBS_OWNERDRAWFIXED|LBS_NOINTEGRALHEIGHT))return false;
        if(!SetWindowSubclass(c(View),listProc,1,0))return false;
        fonts();
        SendMessage(c(PathBox),EM_SETLIMITTEXT,4096,0);
        SetWindowText(c(First),(L"−  "+job.left->endpoint()+L"    "+job.first).c_str());
        for(int i=0;i<int(servers.size());++i){
            Str s=i==0?L"Локальный файл":(i==1?L"Тот же сервер · ":L"SSH · ")+servers[i]->endpoint();
            if(SendMessage(c(Source),CB_ADDSTRING,0,LPARAM(s.c_str()))!=i)return false;
        }
        SendMessage(c(Source),CB_SETCURSEL,0,0);ready=true;select();
        return SetTimer(h,1,80,nullptr)!=0;
    }
    void select(){
        int i=int(SendMessage(c(Source),CB_GETCURSEL,0,0));
        if(i<0 || i>=int(servers.size()))return;
        SetWindowText(c(PathBox),L"");
        // Never seed a local path with untrusted remote text.
        if(i)SetWindowText(c(PathBox),(i==1?job.first.substr(0,job.first.rfind(L'/')+1):job.first).c_str());
        SendMessage(c(PathBox),EM_SETCUEBANNER,TRUE,LPARAM(L"Полный путь к локальному файлу"));
        note(i?L"Введите полный путь на сервере, начиная с /  ·  Только чтение":L"Выберите файл на ПК  ·  Только чтение  ·  До 1 МиБ на файл");
        layout();
    }
    void browse(){
        if(SendMessage(c(Source),CB_GETCURSEL,0,0)!=0 || picking)return;
        Microsoft::WRL::ComPtr<IFileOpenDialog> dlg;
        if(FAILED(CoCreateInstance(CLSID_FileOpenDialog,nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&dlg)))){
            note(L"Введите путь к файлу вручную.");return;
        }
        picking=true;
        dlg->SetTitle(L"Сравнить с локальным файлом");
        Microsoft::WRL::ComPtr<IShellItem> item;
        if(SUCCEEDED(dlg->SetOptions(FOS_FORCEFILESYSTEM|FOS_FILEMUSTEXIST|FOS_NOCHANGEDIR|FOS_DONTADDTORECENT|FOS_NODEREFERENCELINKS)) &&
           SUCCEEDED(dlg->Show(owner)) && SUCCEEDED(dlg->GetResult(&item))){
            PWSTR path=nullptr;
            if(SUCCEEDED(item->GetDisplayName(SIGDN_FILESYSPATH,&path))){
                if(h && wcslen(path)<=4096)SetWindowText(c(PathBox),path);
                CoTaskMemFree(path);
            }
        }
        picking=false;
    }
    void start(){
        int i=int(SendMessage(c(Source),CB_GETCURSEL,0,0));
        if(i<0 || i>=int(servers.size()) || busy || viewer || picking)return;
        auto path=text(c(PathBox));
        if(!reviewable(path) || (i && (path.front()!=L'/' || path.back()==L'/'))){note(L"Укажите полный путь к обычному файлу.");return;}
        if(!route(job.left) || (i && !route(servers[i]))){note(L"Сеанс SSH изменился. Откройте список файлов заново.");return;}
        job.right=servers[i];job.second=path;job.done=false;job.stop=false;job.problem.clear();job.model={};
        busy=true;note(L"Чтение файлов…");SetFocus(c(Exit));layout();
        try{worker=std::thread([this]{job.run();});}
        catch(...){busy=false;job.right.reset();note(L"Не удалось начать сравнение.");layout();}
    }
    void close(){
        if(picking || !h)return;
        if(busy){job.stop=true;closing=true;note(L"Остановка…");return;}
        const bool restore=IsWindowVisible(h) && GetActiveWindow()==owner;
        DestroyWindow(h);
        if(restore && IsWindow(origin) && anchor->live()){
            files_sync(owner);
            if(IsWindowVisible(origin)){SetActiveWindow(origin);SetFocus(GetDlgItem(origin,side?ListR:List));}
        }
    }
    void tick(){
        if(picking)return;
        if(!live() || anchor->locked() || job.left->locked() || (job.right && job.right->locked())){
            closing=true;job.stop=true;
        }
        if(busy && !job.done)return;
        bool finished=busy;
        if(busy){worker.join();busy=false;}
        if(closing){close();return;}
        if(!finished)return;
        if(!route(job.left) || (job.right && !route(job.right)))job.problem=L"Сеанс SSH изменился. Сравнение отменено.";
        if(!job.problem.empty()){
            job.model={};job.right.reset();note(job.problem);layout();return;
        }
        SetWindowText(c(Second),(L"+  "+(job.right?job.right->endpoint():Str(L"Локально"))+L"    "+job.second).c_str());
        viewer=diffdock::reading=true;pair=false;chosen=0;wrapWidth=0;
        expanded.assign(job.model.rows.size(),false);
        SendMessage(owner,WM_APP+79,0,0);layout();
        if(IsWindowVisible(h) && GetFocus()==c(Exit))SetFocus(c(job.model.groups?View:Return));
    }
    void layout(){
        if(!ready)return;
        RECT r{};GetClientRect(h,&r);int w=r.right,p=px(9),gap=px(5),bh=px(27),y=px(6);
        bool narrow=w<px(520),local=SendMessage(c(Source),CB_GETCURSEL,0,0)==0;
        auto place=[&](int id,int x,int top,int width,int ht,bool show=true){
            HWND b=c(id);
            if(show)MoveWindow(b,x,top,std::max(1,width),std::max(1,ht),TRUE);
            ShowWindow(b,show?SW_SHOWNA:SW_HIDE);
        };
        int end=w-p-px(75);
        place(Exit,end,y,px(75),bh);
        place(First,p,y,viewer?w/2-p-gap:end-p-gap,bh);
        place(Second,w/2,y,end-w/2-gap,bh,viewer);
        y+=bh+gap;
        int combo=narrow?w-p*2:std::min(px(250),w/3);
        place(Source,p,y,combo,px(245),!viewer);
        int x=narrow?p:p+combo+gap,entry=y+(narrow?bh+gap:0);
        int run=w-p-px(89),pick=run-gap-px(72);
        place(PathBox,x,entry,(local?pick:run)-x-gap,bh,!viewer);
        place(BrowseFile,pick,entry,px(72),bh,!viewer&&local);
        place(Start,run,entry,px(89),bh,!viewer);
        for(int id:{Source,PathBox,BrowseFile,Start})EnableWindow(c(id),!busy);
        bool diff=viewer && job.model.groups>0;
        int dx=narrow?px(80):px(101);
        place(Compact,p,y,dx,bh,diff);place(Pair,p+dx+gap,y,dx,bh,diff);
        x=p+2*(dx+gap);place(Previous,x,y,bh,bh,diff);place(Next,x+bh+gap,y,bh,bh,diff);
        place(Return,w-p-px(105),y,px(105),bh,viewer);
        y+=bh+gap;
        place(StatusLine,p,viewer?r.bottom-px(29):entry+bh+gap,w-p*2,px(25));
        place(View,0,y,w,r.bottom-y-px(30),viewer);
        if(viewer){
            GetClientRect(c(View),&r);
            if(wrapWidth!=r.right){wrapWidth=r.right;rebuild();}
        }
        InvalidateRect(h,nullptr,TRUE);
    }
    void point(int which){
        if(groups.empty())return;
        int n=int(groups.size());chosen=(which+n)%n;
        SendMessage(c(View),LB_SETCURSEL,groups[chosen],0);
        note(to_wstring(chosen+1)+L" из "+to_wstring(n)+L"    ·    F7 / Shift+F7    ·    Только чтение");
        InvalidateRect(c(View),nullptr,FALSE);
    }
    void rebuild(){
        auto list=c(View);SendMessage(list,WM_SETREDRAW,FALSE,0);
        rows.clear();groups.clear();
        HDC dc=GetDC(list);auto font0=SelectObject(dc,mono);
        int width=std::max(px(12),wrapWidth/(pair?2:1)-px(78));
        auto slice=[&](const Str& s,int& at){
            Span part{at,0};int avail=std::min(512,int(s.size())-at);
            if(avail>0){
                SIZE size{};int fit=0;
                GetTextExtentExPointW(dc,s.data()+at,avail,width,&fit,nullptr,&size);
                int len=std::max(1,fit);
                if(at+len<int(s.size()) && IS_HIGH_SURROGATE(s[at+len-1]))len+=len==1?1:-1;
                part.len=len;at+=len;
            }
            return part;
        };
        const auto& data=job.model.rows;
        for(int i=0;i<int(data.size());++i){
            const auto& r=data[i];bool common=r.group<0;
            if(!pair && common && (!i || data[i-1].group>=0)){
                int end=i+1;while(end<int(data.size()) && data[end].group<0)++end;
                rows.push_back({i,end-i});if(!expanded[i]){i=end-1;continue;}
            }
            if(!common && r.group==int(groups.size()))groups.push_back(int(rows.size()));
            int a=0,b=0;
            if(pair || r.left){
                do{
                    auto l=slice(r.a,a),v=pair?slice(r.b,b):Span{};
                    rows.push_back({i,0,l,v,true,pair});
                }while(a<int(r.a.size()) || (pair && b<int(r.b.size())));
            }
            if(!pair && !common && r.right)do{
                auto v=slice(r.b,b);rows.push_back({i,0,{},v,false,true});
            }while(b<int(r.b.size()));
        }
        SelectObject(dc,font0);ReleaseDC(list,dc);
        SendMessage(list,LB_SETCOUNT,rows.size(),0);
        if(groups.empty())note(job.model.status+L"    ·    Только чтение");else point(chosen);
        SendMessage(list,WM_SETREDRAW,TRUE,0);InvalidateRect(list,nullptr,TRUE);
        InvalidateRect(c(Compact),nullptr,TRUE);InvalidateRect(c(Pair),nullptr,TRUE);
    }
    void choose(bool toggle){
        int i=int(SendMessage(c(View),LB_GETCURSEL,0,0));if(i<0 || i>=int(rows.size()))return;
        auto row=rows[i];int group=job.model.rows[row.index].group;
        if(row.fold && toggle){
            expanded[row.index]=!expanded[row.index];rebuild();
            SendMessage(c(View),LB_SETCURSEL,i,0);
        }else if(group>=0){
            chosen=group;note(to_wstring(group+1)+L" из "+to_wstring(groups.size())+L"    ·    F7 / Shift+F7    ·    Только чтение");
            InvalidateRect(c(View),nullptr,FALSE);
        }
    }
    void draw(DRAWITEMSTRUCT& d){
        HDC dc=d.hDC;RECT box=d.rcItem;auto saved=SaveDC(dc);
        if(d.CtlID!=View){
            bool on=(d.CtlID==Compact && !pair)||(d.CtlID==Pair && pair)||d.CtlID==Start;
            fill(dc,box,(d.itemState&ODS_SELECTED)?line:on?selected:RGB(37,47,65));
            SelectObject(dc,font);label(dc,box,text(d.hwndItem),d.itemState&ODS_DISABLED?muted:on?jade:ink,DT_CENTER);
        }else if(d.itemID<rows.size()){
            const auto& v=rows[d.itemID];const auto& r=job.model.rows[v.index];
            if(v.fold){
                fill(dc,box,RGB(23,33,49));box.left+=px(14);SelectObject(dc,font);
                label(dc,box,expanded[v.index]?L"Свернуть совпадающие строки":L"Показать совпадающие строки: "+to_wstring(v.fold),muted);
            }else{
                SelectObject(dc,mono);SetBkMode(dc,TRANSPARENT);
                auto cell=[&](bool second,RECT area,Span part){
                    const Str& s=second?r.b:r.a;int number=second?r.right:r.left;
                    bool changed=r.group>=0 && number;
                    auto color=changed?(second?jade:amber):ink;
                    fill(dc,area,!changed?field:second?RGB(18,53,46):RGB(54,43,36));
                    if(!number || (part.start && !part.len))return;
                    RECT num=area;num.right=num.left+px(52);
                    if(!part.start)label(dc,num,to_wstring(number),changed?color:muted,DT_RIGHT);
                    area.left=num.right+px(6);
                    if(!part.start && changed)label(dc,area,second?L"+":L"−",color);
                    area.left+=px(16);
                    int start=int(second?r.bStart:r.aStart),len=int(second?r.bLen:r.aLen);
                    int at=part.start;
                    for(int end:{start,start+len,part.start+part.len}){
                        end=std::min(end,part.start+part.len);if(end<=at)continue;
                        SIZE size{};GetTextExtentPoint32W(dc,s.data()+at,end-at,&size);
                        bool mark=changed && at>=start && at<start+len;
                        if(mark)fill(dc,{area.left,area.top+px(2),std::min(area.right,area.left+size.cx),area.bottom-px(2)},second?RGB(24,103,75):RGB(114,76,34));
                        SetTextColor(dc,mark?ink:color);
                        ExtTextOutW(dc,area.left,area.top+(area.bottom-area.top-size.cy)/2,ETO_CLIPPED,&area,s.data()+at,end-at,nullptr);
                        area.left+=size.cx;at=end;
                    }
                };
                int mid=box.right/2;
                if(v.left)cell(false,{0,box.top,pair?mid:box.right,box.bottom},v.a);
                if(v.right)cell(true,{pair?mid:0,box.top,box.right,box.bottom},v.b);
                if(pair)fill(dc,{mid,box.top,mid+1,box.bottom},line);
                if(chosen==r.group)fill(dc,{0,box.top,px(3),box.bottom},RGB(132,191,250));
            }
        }
        if(d.itemState&ODS_FOCUS)DrawFocusRect(dc,&box);
        RestoreDC(dc,saved);
    }
    void command(int id,int event){
        if(busy || picking || !ready)return;
        if(!viewer){
            if(id==Start)start();else if(id==BrowseFile)browse();
            else if(id==Source && event==CBN_SELCHANGE)select();
            return;
        }
        if(id==Previous || id==Next)point(chosen+(id==Next?1:-1));
        if(id==Compact || id==Pair){pair=id==Pair;rebuild();SetFocus(c(View));}
        if(id==View && event==LBN_SELCHANGE)choose(false);
        if(id==Return){
            viewer=diffdock::reading=false;rows.clear();groups.clear();job.model={};job.right.reset();
            SendMessage(c(View),LB_SETCOUNT,0,0);note(L"Выберите второй файл  ·  Только чтение");
            SendMessage(owner,WM_APP+79,0,0);layout();SetFocus(c(PathBox));
        }
    }
};

LRESULT CALLBACK listProc(HWND list,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR,DWORD_PTR){
    auto d=active;
    if(msg==WM_NCDESTROY)RemoveWindowSubclass(list,listProc,1);
    auto result=DefSubclassProc(list,msg,wp,lp);
    if(msg==WM_LBUTTONUP && d && d->viewer && d->h && list==d->c(View)){
        auto hit=SendMessage(list,LB_ITEMFROMPOINT,0,lp);
        auto index=SendMessage(list,LB_GETCURSEL,0,0);
        if(!HIWORD(hit) && LOWORD(hit)==index && size_t(index)<d->rows.size() && d->rows[index].fold){
            RECT r{};POINT p{GET_X_LPARAM(lp),GET_Y_LPARAM(lp)};
            if(SendMessage(list,LB_GETITEMRECT,index,LPARAM(&r))!=LB_ERR && PtInRect(&r,p))d->choose(true);
        }
    }
    return result;
}
LRESULT CALLBACK procedure(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    auto d=active;if(!d)return DefWindowProc(h,msg,wp,lp);
    if(msg==WM_NCCREATE)d->h=h;
    if(h!=d->h)return DefWindowProc(h,msg,wp,lp);
    switch(msg){
    case WM_TIMER:d->tick();return 0;
    case WM_CLOSE:d->close();return 0;
    case WM_COMMAND:
        if(LOWORD(wp)==Exit)d->close();else d->command(LOWORD(wp),HIWORD(wp));return 0;
    case WM_DRAWITEM:d->draw(*reinterpret_cast<DRAWITEMSTRUCT*>(lp));return TRUE;
    case WM_MEASUREITEM:reinterpret_cast<MEASUREITEMSTRUCT*>(lp)->itemHeight=d->px(23);return TRUE;
    case WM_SIZE:d->layout();return 0;
    case WM_CTLCOLORLISTBOX:case WM_CTLCOLOREDIT:case WM_CTLCOLORSTATIC:{
        int id=GetDlgCtrlID(HWND(lp));bool plain=msg==WM_CTLCOLORSTATIC;
        SetBkColor(HDC(wp),plain?panel:field);SetTextColor(HDC(wp),id==First?amber:id==Second?jade:ink);
        return LRESULT(plain?d->bg:d->paper);
    }
    case WM_ERASEBKGND:{RECT r{};GetClientRect(h,&r);FillRect(HDC(wp),&r,d->bg);return TRUE;}
    case WM_NCDESTROY:
        KillTimer(h,1);d->h=nullptr;diffdock::anchor=nullptr;diffdock::reading=false;
        active.reset();PostMessage(d->owner,WM_APP+79,0,0);break;
    }
    return DefWindowProc(h,msg,wp,lp);
}
bool filter(MSG* m){
    auto d=active;if(!d || !d->h || !IsChild(d->h,m->hwnd))return false;
    int id=GetDlgCtrlID(m->hwnd);
    if(id==Source && SendMessage(m->hwnd,CB_GETDROPPEDSTATE,0,0))return false;
    if(m->wParam==VK_ESCAPE){d->close();return true;}
    if(m->wParam==VK_TAB){SetFocus(GetNextDlgTabItem(d->h,m->hwnd,GetKeyState(VK_SHIFT)<0));return true;}
    if(m->wParam==VK_F7 && d->viewer){d->point(d->chosen+(GetKeyState(VK_SHIFT)<0?-1:1));return true;}
    if(m->wParam==VK_RETURN){
        if(!(m->lParam&(1L<<30))){
            if(id==View)d->choose(true);else if(id==PathBox)d->start();else SendMessage(m->hwnd,BM_CLICK,0,0);
        }
        return true;
    }
    return false;
}
void sync(HWND owner){
    auto d=active;if(!d || d->owner!=owner || !d->ready)return;
    RECT r{};
    if(!files_area(owner,d->anchor->target.tab,&r)){ShowWindow(d->h,SW_HIDE);return;}
    int dpi=GetDpiForWindow(owner);if(dpi && dpi!=d->dpi){d->dpi=dpi;d->fonts();d->layout();}
    GetClientRect(owner,&r);float scale=d->dpi/96.f;
    int height=int(diffdock::height(r.bottom/scale)*scale+.5f);
    SetWindowPos(d->h,HWND_TOP,0,r.bottom-height,r.right,height,SWP_SHOWWINDOW|SWP_NOACTIVATE);
}
void open(UI& u,int side,int index){
    if(!u.h || u.modal || u.drag || u.picker || u.job || u.background || u.closing || (side && !u.twin))return;
    auto& pane=u.panes[side];
    if(index<0 || size_t(index)>=pane.rows.size() || pane.rows[index].kind || !pane.live() || u.blocked(pane.server))return;
    if(pane.cwd.empty() || text(u.path(side))!=pane.cwd){u.status(L"Сначала откройте папку через Enter.");return;}
    if(active){u.status(L"Сначала закройте открытое сравнение.");return;}
    auto d=std::make_shared<Dock>();d->owner=u.owner;d->origin=u.h;d->side=side;d->dpi=u.dpi;
    d->anchor=u.servers.front();d->job.left=pane.server;d->job.first=UI::join(pane.cwd,pane.rows[index].name);
    if(!reviewable(d->job.first) || !route(pane.server)){u.status(L"Недоступный путь или сеанс SSH.");return;}
    d->servers={nullptr,pane.server};
    for(auto& s:u.servers)if(s && s->live() && !s->locked() &&
        std::find(d->servers.begin(),d->servers.end(),s)==d->servers.end())d->servers.push_back(s);
    WNDCLASSW wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=procedure;wc.lpszClassName=name;
    wc.hCursor=LoadCursor(nullptr,IDC_ARROW);RegisterClassW(&wc);active=d;
    auto h=CreateWindowExW(WS_EX_CONTROLPARENT,name,L"Сравнение файлов",WS_CHILD|WS_CLIPCHILDREN|WS_CLIPSIBLINGS,
                          0,0,1,1,u.owner,HMENU(INT_PTR(4800)),wc.hInstance,nullptr);
    if(!h || !d->create()){
        if(h)DestroyWindow(h);active.reset();u.status(L"Не удалось открыть сравнение.");return;
    }
    diffdock::anchor=u.tab();ShowWindow(u.h,SW_HIDE);
    SendMessage(u.owner,WM_APP+79,0,0);SetActiveWindow(u.owner);SetFocus(d->c(PathBox));
}
}
