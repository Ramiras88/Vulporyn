// Included once by window.cpp. The viewer owns snapshots, never a PTY writer.
namespace output_search {
using std::wstring;
using std::to_wstring;
using namespace workspace_ui;
struct Snapshot;
extern "C" {
Snapshot* vp_search_capture(const Tab*,unsigned);
void vp_search_free(Snapshot*);
unsigned vp_search_rows(const Snapshot*);
const wchar_t* vp_search_line(const Snapshot*,unsigned);
unsigned vp_search_level(const Snapshot*,unsigned);
unsigned vp_search_find(Snapshot*,const wchar_t*,unsigned,unsigned,unsigned);
unsigned vp_search_hit(const Snapshot*,unsigned,unsigned*,unsigned*);
bool vp_search_changed(const Tab*,const Snapshot*);
}
constexpr wchar_t cls[]=L"VulporynSearch";
constexpr unsigned maxHits=5000;
enum Id {Query=4301,Back,Forward,Scope,Level,Hold,Mode,Dismiss,View,Matches,Status};
constexpr const wchar_t* filters[]={L"Все уровни",L"WARN и выше",L"Ошибки",L"INFO",L"DEBUG"};
struct Source {
  int page; bool second; Tab* key; wstring title;
  std::unique_ptr<Snapshot,decltype(&vp_search_free)> data{nullptr,vp_search_free};
  bool valid() const {
    return size_t(page)<tabs.size() && (second?tabs[page].other:tabs[page].p)==key;
  }
  const wchar_t* line(unsigned i) const {
    auto s=vp_search_line(data.get(),i); return s?s:L"";
  }
};
struct Hit {int src;unsigned row,a,b;};
struct Viewer;
static std::shared_ptr<Viewer> current;
struct Viewer {
  HWND h{},owner{};
  HFONT font{},fixed{};
  int dpi=96,level=0,pos=0,shown=-1;
  bool all=false,drawer=false,paused=false,locked=false,limited=false,waiting=false;
  std::vector<Source> src;
  std::vector<Hit> hits;
  std::vector<int> offsets;
  wstring query;
  ~Viewer(){DeleteObject(font);DeleteObject(fixed);}
  int px(int n)const{return MulDiv(n,dpi,96);}
  HWND get(int id)const{return GetDlgItem(h,id);}
  void unlock(){if(locked && IsWindow(owner)) EnableWindow(owner,TRUE);locked=false;}
  void close(){
    unlock();DestroyWindow(h);
    if(IsWindow(owner)){SetActiveWindow(owner);SetFocus(owner);InvalidateRect(owner,nullptr,FALSE);}
  }
  bool create(){
    dpi=GetDpiForWindow(owner);
    auto face=[&](int size,const wchar_t* name){return CreateFontW(-px(size),0,0,0,FW_NORMAL,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,name);};
    font=face(13,L"Segoe UI"); fixed=face(15,L"Consolas");
    auto add=[&](int id,const wchar_t* type,const wchar_t* title,DWORD style){
      HWND c=CreateWindowExW(0,type,title,WS_VISIBLE|WS_CHILD|style,0,0,1,1,h,HMENU(INT_PTR(id)),GetModuleHandleW(nullptr),nullptr);
      if(c)SendMessageW(c,WM_SETFONT,WPARAM(id==View?fixed:font),FALSE);
      return c!=nullptr;
    };
    if(!add(Query,L"EDIT",L"",ES_AUTOHSCROLL|WS_TABSTOP|WS_BORDER))return false;
    SendMessageW(get(Query),EM_SETLIMITTEXT,256,0);
    SendMessageW(get(Query),EM_SETCUEBANNER,TRUE,LPARAM(L"Найти текст"));
    const wchar_t* captions[]={L"Назад",L"Далее",L"Эта область",filters[0],L"Пауза",L"Список",L"Закрыть"};
    for(int id=Back;id<=Dismiss;++id)
      if(!add(id,L"BUTTON",captions[id-Back],BS_OWNERDRAW|WS_TABSTOP))return false;
    if(!add(View,L"EDIT",L"",ES_READONLY|ES_MULTILINE|ES_NOHIDESEL|ES_AUTOVSCROLL|WS_VSCROLL|WS_TABSTOP))return false;
    SendMessageW(get(View),EM_SETLIMITTEXT,2200000,0);
    if(!add(Matches,L"LISTBOX",L"",LBS_OWNERDRAWFIXED|LBS_NODATA|LBS_NOTIFY|LBS_NOINTEGRALHEIGHT|WS_TABSTOP|WS_VSCROLL))return false;
    SendMessageW(get(Matches),LB_SETITEMHEIGHT,0,px(48));
    return add(Status,L"STATIC",L"",SS_LEFT|SS_CENTERIMAGE|SS_NOPREFIX|SS_ENDELLIPSIS);
  }
  void arrange(){
    RECT r{};GetClientRect(owner,&r);POINT o{0,px(30)};ClientToScreen(owner,&o);
    int w=MulDiv(r.right,96,dpi),height=MulDiv(r.bottom,96,dpi)-30;
    SetWindowPos(h,HWND_TOP,o.x,o.y,r.right,r.bottom-px(30),SWP_NOACTIVATE);
    auto place=[&](int id,int x,int y,int width,int tall){MoveWindow(get(id),px(x),px(y),px(width),px(std::max(1,tall)),TRUE);};
    const bool wrap=w<770;
    int width=wrap?w-134:w-603;
    place(Query,8,7,width,26);place(Back,width+12,6,54,28);place(Forward,width+68,6,54,28);
    int x=wrap?6:width+126, y=wrap?38:6;
    int widths[]={104,108,100,72,76};
    for(int id=Scope;id<=Dismiss;++id){
      int n=widths[id-Scope]; if(w<480)n-=id==Scope||id==Hold?10:7;
      place(id,x,y,n,28);x+=n+2;
    }
    int topY=y+34,foot=26,room=height-topY-foot;
    int listW=drawer && w>=730?304:0;
    int listH=drawer && !listW?std::min(144,std::max(38,room/3)):0;
    place(View,0,topY+listH,w-listW,room-listH);
    place(Matches,listW?w-listW:0,topY,listW?listW:w,listW?room:listH);
    ShowWindow(get(Matches),drawer?SW_SHOWNA:SW_HIDE);
    place(Status,9,height-foot,w-18,foot);
    SetWindowTextW(get(Mode),drawer?L"Строка":L"Список");
    InvalidateRect(h,nullptr,TRUE);
  }
  bool discover(){
    src.clear();limited=false;shown=-1;
    for(int i=0;i<int(tabs.size());++i){
      auto& p=tabs[i];
      for(int k=0;k<=(p.other?1:0);++k){
        auto key=k?p.other:p.p;
        if(!all && key!=cur())continue;
        wstring title=to_wstring(i+1)+L" · "+p.label();
        if(p.other) title+=p.bottom?(k?L" · низ":L" · верх"):(k?L" · справа":L" · слева");
        src.push_back({i,k!=0,key,title});
      }
    }
    return !src.empty();
  }
  bool capture(bool force){
    bool changed=false;
    for(auto& s:src){
      if(!s.valid()){close();return false;}
      if(!force && s.data && !vp_search_changed(s.key,s.data.get()))continue;
      if(paused && s.data && !force){waiting=true;continue;}
      unsigned budget=all?std::clamp(20000u/unsigned(src.size()),64u,10000u):10000u;
      auto next=vp_search_capture(s.key,budget);
      if(!next){close();return false;}
      s.data.reset(next);changed=true;
    }
    if(changed) shown=-1;
    return changed;
  }
  void status(){
    wstring st=query.empty()?L"Просмотр":hits.empty()?L"Нет совпадений":to_wstring(pos+1)+L" / "+to_wstring(hits.size())+(limited?L"+":L"");
    if(paused)st+=waiting?L"   ·   Пауза: есть новый вывод":L"   ·   Пауза";
    if(shown>=0)st+=L"   ·   "+src[shown].title;
    if(limited)st+=L"   ·   Уточните запрос";
    SetWindowTextW(get(Status),st.c_str());
  }
  void display(){
    const Hit* hit=hits.empty()?nullptr:&hits[pos];
    int id=hit?hit->src:0;
    if(!hit)for(int i=0;i<int(src.size());++i) if(src[i].key==cur())id=i;
    auto& s=src[id];if(!s.valid()){close();return;}
    if(hit && cur()!=s.key){active=s.page;tabs[active].second=s.second;layout(owner);}
    HWND view=get(View);
    SendMessageW(view,WM_SETREDRAW,FALSE,0);
    if(shown!=id){
      shown=id;wstring buf;
      auto n=vp_search_rows(s.data.get());offsets.assign(n,-1);
      for(unsigned j=0;j<n;++j){
        if(level){unsigned v=vp_search_level(s.data.get(),j);
          if((level==1 && v<3)||(level==2 && v<4)||(level==3 && v!=2)||(level==4 && v!=1))continue;}
        offsets[j]=int(buf.size());buf+=s.line(j);buf+=L"\r\n";
      }
      SetWindowTextW(view,buf.empty()?L"Нет строк выбранного уровня.":buf.c_str());
    }
    if(hit && hit->row<offsets.size() && offsets[hit->row]>=0){
      int start=offsets[hit->row];
      SendMessageW(view,EM_SETSEL,start+hit->a,start+hit->b);
      SendMessageW(view,EM_SCROLLCARET,0,0);
      int line=int(SendMessageW(view,EM_LINEFROMCHAR,start+hit->a,0));
      int firstLine=int(SendMessageW(view,EM_GETFIRSTVISIBLELINE,0,0));
      SendMessageW(view,EM_LINESCROLL,0,line-firstLine-4);
    }else{
      int len=GetWindowTextLengthW(view);SendMessageW(view,EM_SETSEL,len,len);SendMessageW(view,EM_SCROLLCARET,0,0);
    }
    SendMessageW(view,WM_SETREDRAW,TRUE,0);InvalidateRect(view,nullptr,TRUE);
    SendMessageW(get(Matches),LB_SETCURSEL,hit?pos:-1,0);
    status();
  }
  void find(bool reset){
    KillTimer(h,2);wchar_t q[257]{};GetWindowTextW(get(Query),q,257);query=q;
    hits.clear();limited=false;
    if(!query.empty())for(int i=0;i<int(src.size());++i){
      auto snap=src[i].data.get();
      unsigned n=vp_search_find(snap,query.c_str(),unsigned(query.size()),level,maxHits+1-unsigned(hits.size()));
      for(unsigned j=0;j<n;++j){
        if(hits.size()==maxHits){limited=true;break;}
        unsigned a=0,b=0,row=vp_search_hit(snap,j,&a,&b);
        if(row<vp_search_rows(snap) && b>a)hits.push_back({i,row,a,b});
      }
      if(limited)break;
    }
    if(reset || pos>=int(hits.size()))pos=0;
    SendMessageW(get(Matches),LB_SETCOUNT,hits.size(),0);
    InvalidateRect(get(Matches),nullptr,TRUE);
    for(int id:{Back,Forward})EnableWindow(get(id),!hits.empty());
    display();
  }
  void step(int delta){
    if(hits.empty())return;
    int n=int(hits.size());pos=(pos+n+delta)%n;display();
  }
  void command(int id){
    switch(id){
    case Back:case Forward:step(id==Back?-1:1);break;
    case Mode:
      drawer=!drawer;arrange();
      if(!sessions_ui::writeFlag(L"search-layout",drawer?'B':'A'))SetWindowTextW(get(Status),L"Не удалось сохранить вид поиска.");
      break;
    case Scope:{
      // Changing scope must not refresh the pane the reader froze.
      auto previous=std::move(src);
      all=!all;SetWindowTextW(get(Scope),all?L"Все вкладки":L"Эта область");
      waiting=false;hits.clear();
      if(!discover()){close();return;}
      if(paused)for(auto& next:src)for(auto& old:previous)
        if(next.key==old.key && old.valid())next.data=std::move(old.data);
      capture(!paused);
      if(h)find(true);
      break;}
    case Level:
      level=(level+1)%5;SetWindowTextW(get(Level),filters[level]);shown=-1;find(true);break;
    case Hold:
      paused=!paused;waiting=false;SetWindowTextW(get(Hold),paused?L"Продолжить":L"Пауза");
      if(!paused && capture(true))find(false);else if(h)status();break;
    case Dismiss:close();return;
    }
    if(h)SetFocus(get(Query));
  }
  void draw(const DRAWITEMSTRUCT& d){
    HDC dc=d.hDC; RECT r=d.rcItem;
    if(d.CtlID==Matches){
      bool on=d.itemState&ODS_SELECTED;
      fill(dc,r,on?workspace_ui::selection:panel);
      if(d.itemID>=hits.size())return;
      auto m=hits[d.itemID];auto& s=src[m.src];
      r.left+=px(9);r.right-=px(5);r.bottom=r.top+px(22);
      text(dc,r,font,s.title+L"   :"+to_wstring(m.row+1),on?accent:secondary);
      OffsetRect(&r,0,px(21));auto value=s.line(m.row);
      size_t skip=m.a>17?m.a-17:0;
      if(skip && value[skip]>=0xdc00 && value[skip]<=0xdfff)--skip;
      text(dc,r,fixed,(skip?L"…":L"")+wstring(value+skip,wcsnlen(value+skip,100)),ink);
    }else{
      int id=d.CtlID;bool on=(id==Scope&&all)||(id==Level&&level)||(id==Hold&&paused);
      fill(dc,r,on?RGB(28,57,56):panel);
      if(d.itemState&(ODS_FOCUS|ODS_SELECTED))frame(dc,r,accent);
      wchar_t s[48]{};GetWindowTextW(d.hwndItem,s,48);
      text(dc,r,font,s,(d.itemState&ODS_DISABLED)?secondary:on?accent:ink,DT_CENTER);
    }
  }
};
static LRESULT CALLBACK proc(HWND h,UINT m,WPARAM w,LPARAM l){
  auto p=current;
  if(!p||h!=p->h)return DefWindowProcW(h,m,w,l);
  switch(m){
  case WM_ERASEBKGND:{RECT r;GetClientRect(h,&r);fill(HDC(w),r,panel);return TRUE;}
  case WM_CTLCOLORLISTBOX:case WM_CTLCOLOREDIT:case WM_CTLCOLORSTATIC:{
    HDC dc=HDC(w);auto c=GetDlgCtrlID(HWND(l))==Status?panel:field;
    SetBkColor(dc,c);SetDCBrushColor(dc,c);SetTextColor(dc,ink);return LRESULT(GetStockObject(DC_BRUSH));}
  case WM_DRAWITEM:p->draw(*reinterpret_cast<DRAWITEMSTRUCT*>(l));return TRUE;
  case WM_COMMAND:{
    int id=LOWORD(w);if(!l||HWND(l)!=p->get(id))return 0;
    if(id==Query && HIWORD(w)==EN_CHANGE)SetTimer(h,2,100,nullptr);
    else if(id>=Back && id<=Dismiss && HIWORD(w)==BN_CLICKED)p->command(id);
    else if(id==Matches && HIWORD(w)==LBN_SELCHANGE){
      int n=int(SendMessageW(HWND(l),LB_GETCURSEL,0,0));if(size_t(n)<p->hits.size()){p->pos=n;p->display();}}
    return 0;}
  case WM_TIMER:
    if(w==2)p->find(true);
    else if(w==1){
      if(p->paused && p->waiting)return 0;
      if(p->capture(false))p->find(false);else if(p->h && p->waiting)p->status();
    }
    return 0;
  case WM_CLOSE:p->close();return 0;
  case WM_NCDESTROY:p->unlock();p->h=nullptr;current.reset();break;
  }
  return DefWindowProcW(h,m,w,l);
}
static void open(HWND owner){
  if(current||tabs.empty()||!IsWindowEnabled(owner))return;
  WNDCLASSW wc{};wc.hInstance=GetModuleHandleW(nullptr);wc.lpfnWndProc=proc;
  wc.lpszClassName=cls;wc.hCursor=LoadCursorW(nullptr,IDC_ARROW);
  if(!RegisterClassW(&wc)&&GetLastError()!=ERROR_CLASS_ALREADY_EXISTS)return;
  auto p=std::make_shared<Viewer>();p->owner=owner;
  p->h=CreateWindowExW(WS_EX_TOOLWINDOW,cls,L"Поиск по выводу",WS_POPUP|WS_CLIPCHILDREN,0,0,0,0,owner,nullptr,wc.hInstance,nullptr);
  if(!p->h)return;
  current=p;
  if(!p->create()||!p->discover()){DestroyWindow(p->h);return;}
  p->drawer=sessions_ui::readFlag(L"search-layout")=='B';p->arrange();
  if(!p->capture(true))return;
  p->find(true);p->locked=true;EnableWindow(owner,FALSE);
  ShowWindow(p->h,SW_SHOW);SetActiveWindow(p->h);SetFocus(p->get(Query));SetTimer(p->h,1,750,nullptr);
}
static bool filter(MSG& msg){
  auto p=current;
  if(!p||!p->h||msg.message!=WM_KEYDOWN||!(msg.hwnd==p->h||IsChild(p->h,msg.hwnd)))return false;
  int id=GetDlgCtrlID(msg.hwnd);
  if(msg.wParam==VK_ESCAPE){p->close();return true;}
  if(msg.wParam==VK_TAB){SetFocus(GetNextDlgTabItem(p->h,msg.hwnd,GetKeyState(VK_SHIFT)<0));return true;}
  if(msg.wParam==VK_RETURN||msg.wParam==VK_F3){
    if(msg.wParam==VK_RETURN && id>=Back&&id<=Dismiss)p->command(id);
    else {wchar_t q[257]{};GetWindowTextW(p->get(Query),q,257);
      if(p->query!=q)p->find(true);else p->step(GetKeyState(VK_SHIFT)<0?-1:1);}
    return true;
  }
  return false;
}
} // namespace output_search
