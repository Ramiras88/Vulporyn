// Included after workspaces_ui.inl. An owned, transient popup using the main
// message loop. Only the in-flight job has a timer; it never starts a request.
#include "sessions_api.h"
#include <map>
static bool muxAddTab(HWND owner,Tab* source,void* context,int index);

namespace sessions_ui {
using workspace_ui::fill;
using workspace_ui::frame;
using workspace_ui::text;
using std::wstring;
constexpr wchar_t windowClass[] = L"VulporynSessions";
enum Control {
  List = 4201, Details, Notice, Name, Command, Compact, Drawer, Refresh, New, Join,
  Review, Confirm, End, Kill, Back, Normal, Close
};
enum class View { Browse, Edit, Check, Ending, Busy, Unknown, Missing, Unsupported };
enum Action { Fetch, Create, Terminate };
constexpr COLORREF panel=RGB(24,33,50), edge=RGB(52,65,90), field=RGB(16,23,36),
    ink=RGB(220,227,242), soft=RGB(168,184,206), accent=RGB(92,222,178),
    warn=RGB(244,205,135), danger=RGB(255,170,168), selected=RGB(36,61,66);

// spaces::path is a *file*, not a directory. Only a view flag goes to disk.
static wstring preference(bool create,const wchar_t* name) {
  auto file=spaces::path(create);
  auto slash=file.find_last_of(L"\\/");
  return slash==file.npos?wstring{}:file.substr(0,slash+1)+name;
}
#ifdef VP_PORTABLE
static std::map<wstring,char> temporaryFlags;
#endif
static char readFlag(const wchar_t* name) {
#ifdef VP_PORTABLE
  if(portable::active())return temporaryFlags[name];
#endif
  auto file=preference(false,name);
  if(file.empty()) return false;
  HANDLE f=CreateFileW(file.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,
                       OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
  if(f==INVALID_HANDLE_VALUE) return false;
  char value[2]{}; DWORD n=0;
  bool ok=ReadFile(f,value,sizeof value,&n,nullptr) && n==1;
  CloseHandle(f);
  return ok?value[0]:0;
}
static bool writeFlag(const wchar_t* name,char value) {
#ifdef VP_PORTABLE
  if(portable::active()){temporaryFlags[name]=value;return true;}
#endif
  auto file=preference(true,name);
  if(file.empty()) return false;
  auto tmp=file+L"."+std::to_wstring(GetCurrentProcessId())+L".tmp";
  HANDLE f=CreateFileW(tmp.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
  if(f==INVALID_HANDLE_VALUE) return false;
  DWORD n=0;
  bool ok=WriteFile(f,&value,1,&n,nullptr) && n==1;
  CloseHandle(f);
  if(ok && MoveFileExW(tmp.c_str(),file.c_str(),MOVEFILE_REPLACE_EXISTING|MOVEFILE_WRITE_THROUGH)) return true;
  DeleteFileW(tmp.c_str());
  return false;
}
static bool saveDrawer(bool drawer){return writeFlag(L"sessions-layout",drawer?'B':'A');}
static bool loadDrawer(){return readFlag(L"sessions-layout")=='B';}
struct Panel;
static std::shared_ptr<Panel> current;
static LRESULT CALLBACK ownerProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
static LRESULT CALLBACK childProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);

struct Panel {
  HWND h{},owner{},hot{};
  Tab* source{}; // Identity only. Never hold a reference into tabs across messages.
  void* ctx{};
  wstring host, name, command, status;
  struct Row { wstring name,path,created,clients; };
  std::vector<Row> items;
  View view=View::Unsupported;
  Action job=Fetch;
  int index=-1, dpi=96, footer=0, divider=0;
  bool drawer=false, direct=false, arranging=false, joining=false, locked=false;
  HFONT font{}, strong{}, captionFont{}, code{};
  ~Panel() {
    if(ctx) vp_mux_free(ctx);
    for(auto f:{font,strong,captionFont,code}) if(f) DeleteObject(f);
  }
  HWND ctl(int id) const { return GetDlgItem(h,id); }
  int px(int dip) const { return MulDiv(dip,dpi,96); }
  bool valid() const { return index>=0 && index<int(items.size()); }
  bool visible(int id) const { return (GetWindowLongW(ctl(id),GWL_STYLE)&WS_VISIBLE)!=0; }
  bool live() const {
    return ctx && IsWindow(owner) && active>=0 && active<int(tabs.size()) &&
           cur()==source && !tabInputLocked(source) && !stopped(cur());
  }
  wstring get(int row,int column) const {
    auto s=vp_mux_field(ctx,row,column);
    return s?s:L"";
  }
  int preferred() const {
    switch(view) {
    case View::Browse: return valid()?List:New;
    case View::Edit: return Name;
    case View::Check: case View::Ending: return Back; // Never default to consent.
    case View::Unknown: return Refresh;
    default: return Close;
    }
  }
  bool controls() {
    auto make=[&](int id,LPCWSTR cls,LPCWSTR title,DWORD style) {
      HWND c=CreateWindowExW(0,cls,title,WS_CHILD|WS_TABSTOP|style,0,0,0,0,h,
                             HMENU(INT_PTR(id)),GetModuleHandleW(nullptr),nullptr);
      return c && SetWindowSubclass(c,childProc,id,0);
    };
    auto button=[&](int id,LPCWSTR label){return make(id,L"BUTTON",label,BS_OWNERDRAW);};
    constexpr DWORD readOnly=ES_MULTILINE|ES_READONLY|ES_AUTOVSCROLL|WS_VSCROLL;
    if(!make(List,L"LISTBOX",L"Сессии",LBS_NOTIFY|LBS_OWNERDRAWFIXED|LBS_HASSTRINGS|
             LBS_NOINTEGRALHEIGHT|WS_VSCROLL) ||
       !make(Details,L"EDIT",L"",readOnly) || !make(Notice,L"EDIT",L"",readOnly) ||
       !make(Name,L"EDIT",L"",ES_AUTOHSCROLL) ||
       // Retain pasted line breaks for validation instead of executing a truncated first line.
       !make(Command,L"EDIT",L"",ES_MULTILINE|ES_AUTOHSCROLL|ES_AUTOVSCROLL) ||
       !button(Compact,L"Быстрый список") || !button(Drawer,L"Подробности") ||
       !button(Refresh,L"Обновить список") || !button(New,L"Фоновая сессия") ||
       !button(Join,L"Вернуться") || !button(Review,L"Проверить") ||
       !button(Confirm,L"Создать") || !button(End,L"Завершить сессию…") ||
       !button(Kill,L"Завершить") || !button(Back,L"Назад") ||
       !button(Normal,L"Обычный SSH") || !button(Close,L"Закрыть")) return false;
    SendMessageW(ctl(Name),EM_SETLIMITTEXT,32,0);
    return SetWindowSubclass(owner,ownerProc,UINT_PTR(h),0)!=FALSE;
  }
  void fonts(int next) {
    if(next==dpi && font) return;
    dpi=next;
    auto make=[&](int size,int weight,LPCWSTR face=L"Segoe UI") {
      return CreateFontW(-px(size),0,0,0,weight,FALSE,FALSE,FALSE,DEFAULT_CHARSET,
                         OUT_DEFAULT_PRECIS,CLIP_DEFAULT_PRECIS,CLEARTYPE_QUALITY,DEFAULT_PITCH,face);
    };
    HFONT old[]={font,strong,captionFont,code};
    font=make(14,FW_NORMAL); strong=make(14,FW_SEMIBOLD); captionFont=make(13,FW_NORMAL);
    code=make(14,FW_NORMAL,L"Consolas");
    for(int id=List;id<=Close;++id)
      SendMessageW(ctl(id),WM_SETFONT,WPARAM(id==Command?code:id==Notice?captionFont:font),FALSE);
    SendMessageW(ctl(List),LB_SETITEMHEIGHT,0,px(34));
    for(auto f:old) if(f) DeleteObject(f);
  }
  void describe() {
    wstring detail, note=status;
    if(view==View::Browse && valid()) {
      const auto& row=items[index];
      if(drawer) detail=L"Папка       "+row.path+L"\r\nСоздана    "+row.created+L"\r\nКлиентов  "+row.clients;
      if(row.clients!=L"0") {
        if(!note.empty()) note+=L"\r\n";
        note+=L"Другой клиент останется подключён. Ввод общий.";
      }
    } else if(view==View::Check) {
      detail=host+L"\r\nСессия: "+name+L"\r\nПапка: $HOME\r\n\r\n"+
             (command.empty()?wstring(L"Интерактивная оболочка"):L"Команда:\r\n"+command);
    } else if(view==View::Ending && valid()) {
      detail=host+L"\r\nСессия «"+items[index].name+
             L"» закроется для всех клиентов. Несохранённые данные могут пропасть.";
    }
    for(int id:{Details,Notice}) {
      SetWindowTextW(ctl(id),id==Details?detail.c_str():note.c_str());
      SendMessageW(ctl(id),EM_SETSEL,0,0);
      SendMessageW(ctl(id),EM_SCROLLCARET,0,0);
    }
    SetWindowTextW(ctl(Back),view==View::Ending?L"Отмена":view==View::Check?L"Изменить":L"Назад");
  }
  void arrange() {
    if(!h || arranging || IsIconic(owner)) return;
    arranging=true;
    fonts(int(GetDpiForWindow(owner)));
    RECT client{}; GetClientRect(owner,&client);
    POINT origin{}; ClientToScreen(owner,&origin);
    bool browse=view==View::Browse, listing=browse && valid(), detail=listing && drawer;
    bool edit=view==View::Edit, check=view==View::Check, ending=view==View::Ending;
    bool missing=view==View::Missing, unknown=view==View::Unknown;
    int note=GetWindowTextLengthW(ctl(Notice))? (listing?44:edit?40:missing?128:86):0;
    if(listing && !status.empty() && items[index].clients!=L"0") note+=34;
    int count=std::clamp(int(items.size()),1,8);
    bool hasFooter=browse || edit || check || ending || missing || unknown;
    int wanted=listing?90+34*count+(detail?103:0):edit?223:check?269:ending?204:hasFooter?90:50;
    wanted+=note;
    int width=std::min(px(drawer?310:366),std::max(px(290),int(client.right)-px(18)));
    int y=px(int(barHeight)+(drawer?14:32));
    if(y+px(wanted+32)>client.bottom) y=px(int(barHeight)+5);
    // Tiny terminals may be shorter than the form. Keep this owned popup on the
    // work area, with scrollable content, rather than clipping the confirmation.
    int minimum=listing?90+34+(detail?103:0)+note:wanted;
    int height=std::min(px(wanted),std::max(px(minimum),int(client.bottom)-y-px(8)));
    int leftX=origin.x+(drawer?int(client.right)-width-px(9):(int(client.right)-width)/2);
    int topY=origin.y+y;
    MONITORINFO mi{sizeof(mi)};
    if(GetMonitorInfoW(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&mi)) {
      auto& work=mi.rcWork;
      leftX=std::max(int(work.left),std::min(leftX,int(work.right)-width));
      topY=std::max(int(work.top),std::min(topY,int(work.bottom)-height));
    }
    SetWindowPos(h,nullptr,leftX,topY,width,height,SWP_NOZORDER|SWP_NOACTIVATE);
    auto place=[&](int id,bool show,int x,int y0,int w,int ht) {
      if(!show) { ShowWindow(ctl(id),SW_HIDE); return; }
      SetWindowPos(ctl(id),nullptr,x,y0,w,ht,SWP_NOZORDER|SWP_NOACTIVATE|SWP_SHOWWINDOW);
    };
    const int pad=px(7), inset=px(13), body=width-2*inset;
    place(Close,true,width-px(35),px(4),px(29),px(29));
    if(unknown) place(Refresh,true,width-px(151),height-px(39),px(144),px(32));
    else place(Refresh,browse||missing,width-px(66),px(4),px(29),px(29));
    place(Drawer,browse,width-px(99),px(5),px(28),px(27));
    place(Compact,browse,width-px(127),px(5),px(28),px(27));
    footer=height-px(detail?77:hasFooter?45:5);
    int end=footer-px(4);
    if(note) end-=px(note);
    place(Notice,note!=0,inset,end+px(3),body,px(note)-px(4));
    divider=detail?end-px(70):0;
    place(Details,detail||check||ending,inset,detail?divider+px(6):px(46),body,
          detail?px(61):end-px(48));
    place(List,listing,pad,px(41),width-2*pad,(detail?divider:end)-px(41));
    place(Name,edit,inset+px(5),px(66),body-px(10),px(21));
    place(Command,edit,inset+px(5),px(123),body-px(10),px(21));
    int by=footer+px(6), bh=px(32);
    place(New,browse,pad,by,px(159),bh);
    place(Join,listing,width-px(113),by,px(106),bh);
    place(End,detail,pad,by+px(34),px(155),bh);
    place(Review,edit,width-px(115),by,px(108),bh);
    place(Confirm,check,width-px(115),by,px(108),bh);
    place(Kill,ending,width-px(115),by,px(108),bh);
    place(Back,edit||check||ending,pad,by,px(98),bh);
    place(Normal,missing,pad,by,px(121),bh);
    RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN);
    arranging=false;
  }
  void change(View next,wstring note={}) {
    view=next;
    status=std::move(note);
    describe(); arrange();
    SetFocus(ctl(preferred()));
  }
  void unlock() {
    if(!locked) return;
    locked=false;
    if(IsWindow(owner)) EnableWindow(owner,TRUE);
  }
  void close() {
    if(!h || joining) return;
    unlock();
    DestroyWindow(h);
    if(IsWindow(owner) && IsWindowEnabled(owner)) { SetActiveWindow(owner); SetFocus(owner); }
  }
  void stale() {
    change(View::Unsupported,L"Исходное подключение изменилось. Откройте сессии из нужной вкладки SSH.");
  }
  void attach(int target) {
    if(!live()) { stale(); return; }
    joining=true;
    bool ok=muxAddTab(owner,source,ctx,target);
    joining=false;
    if(!h) return;
    if(ok) { close(); return; }
    change(View::Unknown,target<0?L"Сессия создана, но подключиться не удалось. Обновите список.":
                                   L"Не удалось подключиться. Обновите список.");
  }
  void begin(Action action) {
    if(!live()) { stale(); return; }
    // Arm before dispatch: a timer failure must not strand an unobserved write.
    bool ready=SetTimer(h,1,80,nullptr)!=0;
    job=action;
    int target=job==Terminate?index:-1;
    if(!ready || !vp_mux_begin(ctx,job,target,job==Create?name.c_str():L"",job==Create?command.c_str():L"")) {
      KillTimer(h,1);
      change(View::Unknown,L"Запрос не отправлен. Обновите список."); return;
    }
    SendMessageW(ctl(List),LB_RESETCONTENT,0,0);
    items.clear(); index=-1;
    change(View::Busy,job==Fetch?L"Проверяем сессии…":job==Create?
        L"Создаём сессию… Закрытие окна не отменит запрос.":L"Завершаем сессию… Закрытие окна не отменит запрос.");
  }
  void complete() {
    if(view!=View::Busy || joining) return;
    int result=vp_mux_poll(ctx);
    if(result==-1) return;
    KillTimer(h,1);
    if(result==-3) {
      change(View::Missing,L"На "+host+L" нет tmux. Попросите администратора установить tmux и обновите список. "
          L"В обычной вкладке SSH запустите команду вручную. При отключении она может остановиться.");
      return;
    }
    if(result==-4) {
      change(View::Edit,L"Сессия не создана. Проверьте имя: оно может быть занято."); return;
    }
    if(result==-5) {
      change(View::Unknown,L"Завершение не подтверждено. Сессия могла измениться. Обновите список."); return;
    }
    if(result<0 && result!=-6) {
      change(View::Unknown,L"Статус неизвестен. Проверьте связь и обновите список. Запрос не повторяем."); return;
    }
    wstring created, note;
    if(job==Create) {
      bool interactive=command.empty();
      // -6 has no usable row identity. Report the receipt and only offer
      // a read-only refresh; never join by name or replay the command.
      created=result>=0?get(-1,0):name;
      if(created.empty()) created=name;
      name.clear(); command.clear();
      SetWindowTextW(ctl(Name),L""); SetWindowTextW(ctl(Command),L"");
      if(interactive && result>=0) { attach(-1); return; }
      note=L"Сессия «"+created+L"» создана.";
      if(!interactive) note+=L" Результат команды проверьте в сессии.";
    } else if(job==Terminate) note=L"Сессия завершена.";
    if(result==-6) {
      change(View::Unknown,note+L" Список недоступен. Обновите его, не повторяя действие."); return;
    }
    for(int i=0;i<result;++i) {
      items.push_back({get(i,0),get(i,1),get(i,2),get(i,3)});
      if(SendMessageW(ctl(List),LB_ADDSTRING,0,LPARAM(items.back().name.c_str()))!=i) {
        change(View::Unknown,note+L" Не удалось показать список."); return;
      }
      if(i==0 || items.back().name==created) index=i;
    }
    SendMessageW(ctl(List),LB_SETCURSEL,index,0);
    if(direct) { direct=false; change(View::Edit); return; }
    if(!result && note.empty()) note=L"На этом сервере у вас пока нет сессий.";
    change(View::Browse,note);
  }
  void review() {
    auto value=[&](int id) {
      HWND edit=ctl(id);
      wstring s(GetWindowTextLengthW(edit)+1,0);
      s.resize(GetWindowTextW(edit,s.data(),int(s.size())));
      return s;
    };
    name=value(Name); command=value(Command);
    if(!name.empty() && name.front()==L'-') {
      change(View::Edit,L"Имя не должно начинаться с дефиса."); return;
    }
    if(name.empty() || name.size()>32 || name.find_first_not_of(
        L"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")!=name.npos) {
      change(View::Edit,L"Имя: до 32 символов. Латинские буквы, цифры, дефис или _."); return;
    }
    for(const auto& row:items) if(row.name==name) {
      change(View::Edit,L"Имя занято. Выберите другое."); return;
    }
    if(!spaces::validText(command) || (!command.empty() && command.find_first_not_of(L' ')==command.npos)) {
      change(View::Edit,L"Введите одну строку без управляющих символов или оставьте поле пустым.");
      SetFocus(ctl(Command)); return;
    }
    if(!command.empty() && WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,command.data(),
        int(command.size()),nullptr,0,nullptr,nullptr)>4096) {
      change(View::Edit,L"Сократите команду до 4096 байт в UTF-8."); SetFocus(ctl(Command)); return;
    }
    change(View::Check);
  }
  void choose() {
    int n=int(SendMessageW(ctl(List),LB_GETCURSEL,0,0));
    if(n==index || n<0 || n>=int(items.size())) return;
    index=n;
    describe(); arrange();
  }
  void action(int id) {
    if(!h || joining || !visible(id)) return;
    if(id==Close || id==Normal) { close(); return; } // Ordinary SSH: no paste or execution.
    if(view==View::Busy) return;
    switch(id) {
    case Compact: case Drawer:
      if(drawer!=(id==Drawer)) {
        drawer=id==Drawer;
        if(!saveDrawer(drawer)) status=L"Не удалось сохранить вид списка.";
      }
      change(View::Browse,status); return;
    case Refresh: begin(Fetch); return;
    case New: change(View::Edit); return;
    case Review: review(); return;
    case Back:
      if(view==View::Check) change(View::Edit);
      else if(view==View::Edit && items.empty()) begin(Fetch);
      else change(View::Browse);
      return;
    case Join: case List:
      if(view==View::Browse && valid()) { choose(); attach(index); }
      return;
    case End: if(view==View::Browse && valid()) { choose(); change(View::Ending); } return;
    case Kill: if(view==View::Ending && valid()) begin(Terminate); return;
    case Confirm: if(view==View::Check) begin(Create); return;
    }
  }
  bool key(HWND sourceWnd,WPARAM vk,LPARAM flags) {
    int id=sourceWnd==h?preferred():GetDlgCtrlID(sourceWnd);
    if(vk==VK_ESCAPE) close();
    else if(vk==VK_TAB) {
      HWND next=GetNextDlgTabItem(h,sourceWnd==h?nullptr:sourceWnd,GetKeyState(VK_SHIFT)<0);
      if(next) SetFocus(next);
    } else if(vk==VK_RETURN) {
      if(!(flags&(1L<<30))) action(id==Name || id==Command?Review:id);
    } else if(vk==VK_F5 && visible(Refresh)) {
      if(!(flags&(1L<<30))) action(Refresh);
    } else if(vk=='A' && (id==Name || id==Command) && GetKeyState(VK_CONTROL)<0)
      SendMessageW(sourceWnd,EM_SETSEL,0,-1);
    else return false; // Native list box handles arrows and type-to-select.
    return true;
  }
  void paint(HDC dc) {
    RECT r{}; GetClientRect(h,&r);
    int width=r.right, inset=px(13);
    fill(dc,r,panel); frame(dc,r,edge);
    bool edit=view==View::Edit, check=view==View::Check, ending=view==View::Ending;
    int limit=width-px(view==View::Browse?132:view==View::Missing?70:39);
    auto title=edit?L"Фоновая сессия":check?L"Создать сессию?":ending?L"Завершить сессию?":L"Сессии";
    text(dc,{inset,0,limit,px(37)},strong,title,ink);
    int hostX=px(ending?159:edit||check?140:73);
    if(hostX<limit) text(dc,{hostX,0,limit,px(37)},captionFont,host,soft);
    for(int y:{px(37),divider,footer}) if(y && y<r.bottom-px(6)) fill(dc,{1,y,width-1,y+1},edge);
    if(edit) {
      for(int id:{Name,Command}) {
        int y=id==Name?42:99;
        text(dc,{inset,px(y),width-inset,px(y+18)},captionFont,
             id==Name?L"Имя":L"Команда · необязательно",soft);
        RECT box{inset,px(y+20),width-inset,px(y+49)};
        fill(dc,box,field); frame(dc,box,GetFocus()==ctl(id)?accent:edge);
      }
      text(dc,{inset,px(149),width-inset,px(171)},captionFont,L"Папка: $HOME",soft);
    }
  }
  void draw(const DRAWITEMSTRUCT& d) {
    HDC dc=d.hDC; RECT r=d.rcItem;
    int id=int(d.CtlID);
    if(id==List) {
      if(d.itemID>=items.size()) return;
      const auto& row=items[d.itemID];
      bool on=(d.itemState&ODS_SELECTED)!=0, shared=row.clients!=L"0";
      fill(dc,r,on?selected:panel);
      int x=r.left+px(9), y=(r.top+r.bottom-px(12))/2;
      if(shared) frame(dc,{x+px(4),y-px(3),x+px(19),y+px(9)},warn);
      RECT icon{x,y,x+px(15),y+px(12)};
      fill(dc,icon,on?selected:panel); frame(dc,icon,shared?warn:accent);
      if(!shared) fill(dc,{x+px(4),y+px(7),x+px(9),y+px(7)+1},accent);
      RECT label=r; label.left=x+px(27); label.right-=px(101);
      text(dc,label,font,row.name,on?RGB(195,255,232):ink);
      RECT count=r; count.right-=px(8); count.left=label.right;
      text(dc,count,captionFont,shared?L"Клиентов: "+row.clients:L"Без клиентов",shared?warn:soft,DT_RIGHT);
      if(on && GetFocus()==d.hwndItem) frame(dc,r,accent);
      return;
    }
    bool mode=id==Compact || id==Drawer, on=mode && drawer==(id==Drawer);
    bool hover=hot==d.hwndItem || (d.itemState&ODS_SELECTED);
    bool retry=id==Refresh && view==View::Unknown;
    bool primary=id==Review || id==Join || id==Confirm || retry;
    COLORREF back=primary?(hover?RGB(142,234,203):accent):on?RGB(23,51,49):hover?RGB(43,56,78):panel;
    COLORREF fg=primary?RGB(8,36,28):id==End||id==Kill?danger:on||id==New?accent:mode?soft:ink;
    fill(dc,r,panel);
    auto pen=SelectObject(dc,GetStockObject(DC_PEN));
    auto brushOld=SelectObject(dc,GetStockObject(DC_BRUSH));
    SetDCBrushColor(dc,back); SetDCPenColor(dc,on?RGB(55,121,104):mode?edge:back);
    RoundRect(dc,r.left,r.top,r.right,r.bottom,px(7),px(7));
    if(id==Close || (id==Refresh && !retry) || id==New) {
      int x=id==New?px(13):(r.left+r.right)/2, y=(r.top+r.bottom)/2, a=px(5);
      SetDCPenColor(dc,fg);
      auto line=[&](int x1,int y1,int x2,int y2){ MoveToEx(dc,x1,y1,nullptr); LineTo(dc,x2,y2); };
      if(id==Close) { line(x-a,y-a,x+a,y+a); line(x+a,y-a,x-a,y+a); }
      else if(id==New) { line(x-a,y,x+a,y); line(x,y-a,x,y+a); r.left+=px(17); }
      else {
        Arc(dc,x-a,y-a,x+a+1,y+a+1,x+a,y-a,x+a,y+a);
        line(x+a,y-a,x+a,y); line(x+a,y,x,y);
      }
    }
    SelectObject(dc,brushOld); SelectObject(dc,pen);
    wchar_t label[64]{}; GetWindowTextW(d.hwndItem,label,64);
    if(id!=Close && (id!=Refresh || retry))
      text(dc,r,primary?strong:captionFont,id==Compact?L"А":id==Drawer?L"Б":label,fg,DT_CENTER);
    if(GetFocus()==d.hwndItem) {
      r=d.rcItem; InflateRect(&r,-2,-2); frame(dc,r,primary?field:accent);
    }
  }
};

static LRESULT CALLBACK childProc(HWND c,UINT m,WPARAM w,LPARAM l,UINT_PTR id,DWORD_PTR) {
  auto p=current;
  if(!p || GetParent(c)!=p->h) return DefSubclassProc(c,m,w,l);
  if(m==WM_KEYDOWN && p->key(c,w,l)) return 0;
  if(m==WM_CHAR && (w==VK_RETURN || w==VK_ESCAPE || w==VK_TAB)) return 0;
  if(id>=Compact && m==WM_MOUSEMOVE && p->hot!=c) {
    TRACKMOUSEEVENT track{sizeof(track),TME_LEAVE,c,0};
    TrackMouseEvent(&track); p->hot=c; InvalidateRect(c,nullptr,FALSE);
  } else if(m==WM_MOUSELEAVE && p->hot==c) {
    p->hot=nullptr; InvalidateRect(c,nullptr,FALSE);
  }
  if(m==WM_SETFOCUS || m==WM_KILLFOCUS) {
    InvalidateRect(c,nullptr,FALSE);
    if(id==Name || id==Command) InvalidateRect(p->h,nullptr,FALSE);
  }
  return DefSubclassProc(c,m,w,l);
}
static LRESULT CALLBACK ownerProc(HWND h,UINT m,WPARAM w,LPARAM l,UINT_PTR id,DWORD_PTR) {
  auto p=current;
  if(p && p->locked && UINT_PTR(p->h)==id) {
    // Disabled windows can still receive posted commands. Don't switch/close
    // the originating pane under a confirmation, or send keys into its PTY.
    if(m==WM_COMMAND || m==WM_KEYDOWN || m==WM_SYSKEYDOWN || m==WM_CHAR ||
       m==WM_LBUTTONDOWN || m==WM_LBUTTONDBLCLK || m==WM_MBUTTONUP) return 0;
    if(m==WM_CLOSE) { p->close(); return 0; }
  }
  auto result=DefSubclassProc(h,m,w,l);
  if(p && p->h && (m==WM_MOVE || m==WM_SIZE || m==WM_DPICHANGED)) p->arrange();
  return result;
}
static LRESULT CALLBACK popupProc(HWND h,UINT m,WPARAM w,LPARAM l) {
  auto p=current;
  if(!p || p->h!=h) return DefWindowProcW(h,m,w,l);
  switch(m) {
  case WM_ERASEBKGND: return 1;
  case WM_PAINT: {
    PAINTSTRUCT ps{}; HDC dc=BeginPaint(h,&ps); p->paint(dc); EndPaint(h,&ps); return 0;
  }
  case WM_CTLCOLORSTATIC: case WM_CTLCOLORLISTBOX: case WM_CTLCOLOREDIT: {
    HDC dc=HDC(w); int id=GetDlgCtrlID(HWND(l));
    COLORREF background=id==Name || id==Command?field:panel;
    bool warning=p->view!=View::Browse && p->view!=View::Busy;
    SetTextColor(dc,id==Notice?(warning?warn:soft):ink);
    SetBkColor(dc,background); SetDCBrushColor(dc,background);
    return LRESULT(GetStockObject(DC_BRUSH));
  }
  case WM_MEASUREITEM: reinterpret_cast<MEASUREITEMSTRUCT*>(l)->itemHeight=p->px(34); return TRUE;
  case WM_DRAWITEM: p->draw(*reinterpret_cast<DRAWITEMSTRUCT*>(l)); return TRUE;
  case WM_KEYDOWN: if(p->key(h,w,l)) return 0; break;
  case WM_TIMER: if(w==1) p->complete(); return 0;
  case WM_COMMAND: {
    int id=LOWORD(w);
    if(!l || HWND(l)!=p->ctl(id) || !p->visible(id)) return 0;
    if(id==List && HIWORD(w)==LBN_SELCHANGE) p->choose();
    else if(id==List && HIWORD(w)==LBN_DBLCLK) p->action(List);
    else if(id>=Compact && HIWORD(w)==BN_CLICKED) p->action(id);
    return 0;
  }
  case WM_CLOSE: p->close(); return 0;
  case WM_NCDESTROY:
    KillTimer(h,1);
    RemoveWindowSubclass(p->owner,ownerProc,UINT_PTR(h));
    p->unlock(); p->h=nullptr; current.reset(); break;
  }
  return DefWindowProcW(h,m,w,l);
}
} // namespace sessions_ui

static void showSessions(HWND owner,bool create=false) {
  namespace su=sessions_ui;
  if(auto existing=su::current) {
    if(existing->h) SetActiveWindow(existing->h);
    return;
  }
  if(!IsWindowEnabled(owner) || tabs.empty() || rejectInput(owner)) return;
  auto p=std::make_shared<su::Panel>();
  p->owner=owner; p->source=cur(); p->direct=create;
  p->ctx=vp_mux_open(p->source);
  if(p->ctx) if(auto host=vp_mux_host(p->ctx)) p->host=host;
  p->drawer=su::loadDrawer();
  WNDCLASSW wc{};
  wc.hInstance=GetModuleHandleW(nullptr); wc.lpfnWndProc=su::popupProc;
  wc.lpszClassName=su::windowClass; wc.hCursor=LoadCursorW(nullptr,IDC_ARROW);
  if(!RegisterClassW(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return;
  p->h=CreateWindowExW(WS_EX_TOOLWINDOW,wc.lpszClassName,L"Сессии SSH",WS_POPUP|WS_CLIPCHILDREN,
                       0,0,0,0,owner,nullptr,wc.hInstance,nullptr);
  if(!p->h) return;
  su::current=p;
  p->dpi=int(GetDpiForWindow(owner));
  if(!p->controls()) { DestroyWindow(p->h); return; }
  p->fonts(p->dpi);
  p->locked=true; EnableWindow(owner,FALSE);
  if(!p->ctx || p->host.empty() || !spaces::validText(p->host))
    p->change(su::View::Unsupported,L"Выберите подключённую вкладку SSH с доступом к серверу Linux.");
  else p->begin(su::Fetch);
  ShowWindow(p->h,SW_SHOW); SetActiveWindow(p->h);
  SetFocus(p->ctl(p->preferred()));
}
static bool sessionsFilter(MSG* msg) {
  auto p=sessions_ui::current;
  if(!p || !p->h || !msg) return false;
  if(msg->hwnd==p->owner && msg->message>=WM_KEYFIRST && msg->message<=WM_KEYLAST) return true;
  return msg->message==WM_KEYDOWN && (msg->hwnd==p->h || IsChild(p->h,msg->hwnd)) &&
         p->key(msg->hwnd,msg->wParam,msg->lParam);
}
