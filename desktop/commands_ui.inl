// Included once by window.cpp, after workspaces_ui and search_ui.
#include <uxtheme.h>

namespace commands_ui {
using commands::S;
using workspace_ui::fill;
using workspace_ui::frame;
using workspace_ui::text;
using workspace_ui::panel;
using workspace_ui::field;
using workspace_ui::edge;
using workspace_ui::ink;
using workspace_ui::secondary;
using workspace_ui::accent;
using workspace_ui::danger;

// The renderer consumes values in template order. Show the subject before
// the count even for "docker logs --tail {lines} {container}".
static int visualIndex(const std::vector<S>& names,int i) {
  return names.size()==2 && names[0]==L"lines" ? 1-i : i;
}

static int visibleTop(int row,int firstVisible,int capacity){
  return std::clamp(firstVisible,std::max(0,row-std::max(1,capacity)+1),row);
}

static bool singleLine(const S& s) {
  return s.find_first_of(L"\r\n\x85\u2028\u2029")==S::npos;
}

// A key pressed in the palette can repeat into the terminal after it closes.
// Track individual keys, not a timeout: a new intentional press must work
// even if the release went to another application.
struct HeldKeys {
  bool held[256]{};
  bool consume(UINT msg,WPARAM key,LPARAM flags,bool inside) {
    if(key>=256)return false;
    if(msg==WM_KEYUP || msg==WM_SYSKEYUP){
      bool was=held[key];held[key]=false;return was && !inside;
    }
    if(msg==WM_KEYDOWN || msg==WM_SYSKEYDOWN){
      if(!inside && (flags&(1L<<30)) && held[key])return true;
      held[key]=inside;
    }
    return !inside && (msg==WM_CHAR || msg==WM_SYSCHAR) &&
           (key==VK_RETURN || key==VK_ESCAPE || key==VK_TAB || key==VK_SPACE) && held[key];
  }
};

constexpr wchar_t cls[]=L"VulporynCommands";
enum Id {
  Query=4601,List,Folder,FavFilter,Star,Add,Edit,Insert,Preview,First,Second,Status,Cancel,
  All,Title=4620,Group,Pattern,Save,DeleteItem
};
static bool input(int id) {return id==First || id==Second || (id>=Title && id<=Pattern);}
struct Palette;
static std::shared_ptr<Palette> current;
static HeldKeys keysDown;
static LRESULT CALLBACK childProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
static LRESULT CALLBACK ownerProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);

struct Palette {
  HWND h{},owner{},hover{};
  Tab* target{};
  commands::Store store;
  std::vector<int> rows;
  std::vector<S> groups,names;
  S loadError;
  int selected=-1,dpi=96,pressed=-1;
  bool locked=false,closing=false,busy=false,updating=false,arranging=false;
  bool favorites=false,editing=false,adding=false,problem=false;
  HFONT normal{},strong{},caption{},fixed{},icons{};
  RECT boxes[6]{},placement{};
  static constexpr int boxId[]={Query,First,Second,Title,Group,Pattern};
  ~Palette(){for(auto f:{normal,strong,caption,fixed,icons})if(f)DeleteObject(f);}
  int px(int n)const{return MulDiv(n,dpi,96);}
  HWND get(int id)const{return GetDlgItem(h,id);}
  LRESULT send(int id,UINT msg,WPARAM w=0,LPARAM l=0)const{return SendMessageW(get(id),msg,w,l);}
  bool hasItem()const{return size_t(selected)<store.items.size();}
  bool usable(int id)const{return IsWindowEnabled(get(id)) && IsWindowVisible(get(id));}
  S read(int id)const{
    HWND c=get(id);
    int n=GetWindowTextLengthW(c);
    S s(n+1,L'\0');
    if(GetWindowTextW(c,s.data(),n+1)!=n)return L"\n"; // fail closed on an incomplete read
    s.resize(n);return s;
  }
  void focus(int id){
    if(!usable(id))return;
    SetFocus(get(id));
    if(input(id))send(id,EM_SETSEL,0,-1);
  }
  void unlock(){
    if(!locked)return;
    locked=false;
    if(IsWindow(owner))EnableWindow(owner,TRUE);
  }
  void close(){
    if(!h || closing)return;
    closing=true;target=nullptr;
    HWND foreground=GetActiveWindow();
    bool restore=foreground==h || foreground==owner || (foreground && GetWindow(foreground,GW_OWNER)==h);
    unlock();
    if(h)DestroyWindow(h);
    if(restore && IsWindow(owner) && IsWindowEnabled(owner)){
      SetActiveWindow(owner);SetFocus(owner);
    }
  }
  bool controls(){
    auto make=[&](int id,LPCWSTR type,LPCWSTR caption,DWORD style){
      HWND c=CreateWindowExW(0,type,caption,WS_CHILD|WS_TABSTOP|style,0,0,1,1,h,
                             HMENU(INT_PTR(id)),GetModuleHandleW(nullptr),nullptr);
      return c && SetWindowSubclass(c,childProc,id,0);
    };
    auto button=[&](int id,LPCWSTR label){return make(id,L"BUTTON",label,BS_OWNERDRAW);};
    // Single-line EDIT drops everything after a pasted CR/LF. Keep the
    // complete text for validation, including a trailing newline. The edit
    // limit is deliberately larger than *every* valid field, never its cap.
    auto edit=[&](int id){
      if(!make(id,L"EDIT",L"",ES_MULTILINE|ES_AUTOHSCROLL|ES_AUTOVSCROLL))return false;
      send(id,EM_SETLIMITTEXT,4096);return true;
    };
    constexpr DWORD display=ES_MULTILINE|ES_READONLY|ES_AUTOVSCROLL|WS_VSCROLL;
    if(!make(Query,L"EDIT",L"",ES_AUTOHSCROLL) ||
       !button(All,L"Все") || !button(FavFilter,L"Избранное") ||
       !make(Folder,L"COMBOBOX",L"",CBS_DROPDOWNLIST|CBS_HASSTRINGS|WS_VSCROLL) ||
       !make(List,L"LISTBOX",L"Команды",LBS_NOTIFY|LBS_OWNERDRAWFIXED|LBS_HASSTRINGS|LBS_NOINTEGRALHEIGHT|WS_VSCROLL) ||
       !edit(First) || !edit(Second) || !make(Preview,L"EDIT",L"",display) ||
       !button(Insert,L"Вставить") || !button(Star,L"В избранное") || !button(Edit,L"Изменить") ||
       !button(Add,L"Добавить") || !edit(Title) || !edit(Group) || !edit(Pattern) ||
       !button(Save,L"Сохранить") || !button(DeleteItem,L"Удалить") ||
       !button(Cancel,L"Закрыть") || !make(Status,L"EDIT",L"",display))return false;
    SetWindowTheme(get(List),L"DarkMode_Explorer",nullptr);
    SetWindowTheme(get(Preview),L"DarkMode_Explorer",nullptr);
    SetWindowTheme(get(Status),L"DarkMode_Explorer",nullptr);
    SetWindowTheme(get(Folder),L"DarkMode_CFD",nullptr);
    return SetWindowSubclass(owner,ownerProc,UINT_PTR(h),0)!=FALSE;
  }
  void fonts(){
    int next=int(GetDpiForWindow(owner));
    if(next==dpi && normal)return;
    dpi=next;
    auto font=[&](int size,int weight,LPCWSTR face=L"Segoe UI"){
      return CreateFontW(-px(size),0,0,0,weight,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,face);
    };
    HFONT old[]={normal,strong,caption,fixed,icons};
    normal=font(13,FW_NORMAL);strong=font(13,FW_SEMIBOLD);caption=font(12,FW_NORMAL);
    fixed=font(14,FW_NORMAL,L"Consolas");icons=font(14,FW_NORMAL,L"Segoe MDL2 Assets");
    for(HWND c=GetWindow(h,GW_CHILD);c;c=GetWindow(c,GW_HWNDNEXT)){
      int id=GetDlgCtrlID(c);
      SendMessageW(c,WM_SETFONT,WPARAM(id==Preview||id==Pattern?fixed:id==Status||id==Folder?caption:normal),FALSE);
    }
    send(Folder,CB_SETITEMHEIGHT,WPARAM(-1),px(21));
    send(Folder,CB_SETDROPPEDWIDTH,px(220));
    for(auto f:old)if(f)DeleteObject(f);
  }
  void scrollable(int id){
    // Do not ellipsize commands or errors. Let the native edit wrap and
    // expose a scrollbar when more lines exist than fit in the viewport.
    HWND c=get(id);RECT r{};GetClientRect(c,&r);
    HDC dc=GetDC(c);auto old=SelectObject(dc,HFONT(send(id,WM_GETFONT)));
    TEXTMETRICW tm{};GetTextMetricsW(dc,&tm);SelectObject(dc,old);ReleaseDC(c,dc);
    ShowScrollBar(c,SB_VERT,FALSE);
    if(send(id,EM_GETLINECOUNT)*tm.tmHeight>r.bottom)ShowScrollBar(c,SB_VERT,TRUE);
    send(id,EM_SETSEL,0,0);send(id,EM_SCROLLCARET);
  }
  void notice(const S& s,bool error=false){
    problem=error;SetWindowTextW(get(Status),s.c_str());scrollable(Status);
  }
  void arrange(bool reposition=false){
    if(!h || arranging || closing || IsIconic(owner))return;
    arranging=true;fonts();
    // Keep the popup still while typing, even if the terminal scrolls.
    if(reposition || IsRectEmpty(&placement)){
      RECT client{};GetClientRect(owner,&client);
      int width=std::clamp(int(client.right)-px(16),px(290),px(462));
      int height=std::clamp(int(client.bottom)-px(75),px(156),px(281));
      placement=commandPlacement(owner,width,height);
    }
    RECT r=placement;
    int width=r.right-r.left,height=r.bottom-r.top;
    if(width<px(290) || height<px(156)){arranging=false;close();return;}
    SetWindowPos(h,nullptr,r.left,r.top,width,height,SWP_NOZORDER|SWP_NOACTIVATE);
    int w=MulDiv(width,96,dpi),ht=MulDiv(height,96,dpi);
    auto place=[&](int id,bool show,int x,int y,int wide,int tall){
      if(!show){ShowWindow(get(id),SW_HIDE);return;}
      SetWindowPos(get(id),nullptr,px(x),px(y),px(x+wide)-px(x),px(y+tall)-px(y),
                   SWP_NOZORDER|SWP_NOACTIVATE|SWP_SHOWWINDOW);
    };
    auto box=[&](int i,bool show,int x,int y,int wide,int tall){
      int id=boxId[i];
      boxes[i]=show?RECT{px(x),px(y),px(x+wide),px(y+tall)}:RECT{};
      int inset=id==Query?29:6;
      place(id,show,x+inset,y+(tall-18)/2,wide-inset-4,18);
    };
    bool browse=!editing,detail=browse && hasItem(),tight=ht<222;
    int addW=w<389?30:92,searchH=tight?25:32,margin=tight?3:10;
    int listY=tight?31:82,foot=ht-(tight?20:29),action=foot-(tight?26:36);
    int paramH=tight?24:29,paramY=action-paramH-(tight?2:6);
    int listBottom=detail?(names.empty()?action:paramY)-(tight?2:9):foot-4;
    int listH=listBottom-listY;
    box(0,browse,10,margin,w-addW-50,searchH);
    place(Add,browse,w-addW-36,margin,addW,searchH);
    place(All,browse && !tight,10,48,35,27);
    place(FavFilter,browse,tight?8:48,tight?30:48,96,tight?21:27);
    int folderW=std::clamp(34+7*int(group().size()),92,std::min(161,w/3));
    place(Folder,browse,tight?8:w-folderW-10,tight?52:48,tight?106:folderW,200);
    int listX=tight?120:1;
    place(List,browse && loadError.empty(),listX,listY,w-listX-1,listH);
    int itemH=px(std::min(30,listH));
    if(listH>=90)itemH=std::min(itemH,(px(listBottom)-px(listY))/3);
    send(List,LB_SETITEMHEIGHT,0,itemH);
    // At first population the list is still 1 px tall. LB_SETCURSEL can
    // leave the top index *after* the selection until the viewport is sized.
    int row=int(send(List,LB_GETCURSEL));
    if(browse && row>=0){
      RECT area{};GetClientRect(get(List),&area);
      int firstVisible=int(send(List,LB_GETTOPINDEX));
      int next=visibleTop(row,firstVisible,area.bottom/itemH);
      if(next!=firstVisible)send(List,LB_SETTOPINDEX,next);
    }
    int split=w*60/100,label=w<380?60:66;
    box(1,detail && !names.empty(),12+label,paramY,(names.size()==2?split-5:w-12)-12-label,paramH);
    box(2,detail && names.size()==2,split+45,paramY,w-split-57,paramH);
    place(Preview,detail,12,action+(tight?2:1),w-112,tight?21:34);
    place(Insert,detail,w-92,action,80,tight?24:30);
    place(Star,detail,w-121,foot-1,26,tight?20:24);
    place(Edit,detail,w-92,foot-1,80,tight?20:24);
    int firstY=ht<215?5:37,line=std::min(43,(ht-firstY-67)/3);
    int editH=std::min(30,line-2),barY=ht-(tight?28:40);
    box(3,editing,85,firstY,w-97,editH);
    box(4,editing,85,firstY+line,w-97,editH);
    box(5,editing,85,firstY+2*line,w-97,editH);
    place(DeleteItem,editing && !adding,10,barY,78,tight?24:30);
    place(Save,editing,w-107,barY,96,tight?24:30);
    if(editing)place(Cancel,true,w-192,barY,80,tight?24:30);
    else place(Cancel,true,w-36,margin,27,searchH);
    int statusY=editing?firstY+2*line+editH+3:!loadError.empty()?std::max(listY,80):foot;
    place(Status,true,12,statusY,w-(detail?138:24),editing?barY-statusY-2:ht-statusY-2);
    scrollable(Status);if(detail)scrollable(Preview);
    RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN);
    arranging=false;
  }

  S group()const{
    int n=int(send(Folder,CB_GETCURSEL));
    return size_t(n)<groups.size()?groups[n]:S{};
  }
  void folders(){
    groups={L""};send(Folder,CB_RESETCONTENT);
    send(Folder,CB_ADDSTRING,0,LPARAM(L"Все папки"));
    for(auto& item:store.items){
      if(std::find(groups.begin(),groups.end(),item.group)!=groups.end())continue;
      if(send(Folder,CB_ADDSTRING,0,LPARAM(item.group.c_str()))>=0)groups.push_back(item.group);
    }
    send(Folder,CB_SETCURSEL,0);
  }
  bool render(S& out,S& error)const{
    std::vector<S> values(names.size());
    for(int i=0;i<int(names.size());++i){
      S v=read(First+i);
      if(!singleLine(v)){error=L"Введите значение в одну строку";return false;}
      values[visualIndex(names,i)]=std::move(v);
    }
    return commands::render(store.items[selected].pattern,values,out,error);
  }
  void preview(){
    S out,error;
    bool ok=hasItem() && render(out,error);
    const S& value=(!ok && hasItem())?store.items[selected].pattern:out;
    if(!SetWindowTextW(get(Preview),value.c_str()) || read(Preview)!=value){
      ok=false;error=L"Не удалось показать всю команду";
    }
    scrollable(Preview);
    EnableWindow(get(Insert),ok);
    if(!loadError.empty())notice(loadError,true);
    else if(!hasItem())notice(store.items.empty()?L"Нет команд. Нажмите «Добавить».":L"Нет команд. Измените поиск или фильтр.");
    else if(!ok)notice(error,true);
    else notice(L"Только вставка, без запуска");
  }
  void choose(int row,bool reset=false){
    int next=size_t(row)<rows.size()?rows[row]:-1;
    if(reset || selected!=next){
      selected=next;names.clear();S error;
      if(hasItem() && !commands::fields(store.items[selected].pattern,names,error)){
        names.clear();selected=-1;loadError=error;
      }
      updating=true;
      for(int i=0;i<2;++i){
        S value=i<int(names.size())?commands::initial(names[visualIndex(names,i)]):L"";
        SetWindowTextW(get(First+i),value.c_str());
      }
      updating=false;
    }
    SetWindowTextW(get(Star),hasItem() && store.items[selected].favorite?L"Убрать из избранного":L"В избранное");
    arrange();if(h)preview();
  }
  void refresh(bool reset=false){
    S q=read(Query),folder=group();
    int row=0;rows.clear();send(List,LB_RESETCONTENT);
    for(int i=0;i<int(store.items.size());++i){
      auto& item=store.items[i];
      if((favorites && !item.favorite) || (!folder.empty() && item.group!=folder) || !commands::matches(item,q))continue;
      if(send(List,LB_ADDSTRING,0,LPARAM(item.title.c_str()))<0)break;
      if(i==selected)row=int(rows.size());
      rows.push_back(i);
    }
    send(List,LB_SETCURSEL,row);choose(row,reset);
  }
  void catalog(bool reset){
    editing=false;
    SetWindowTextW(get(Cancel),L"Закрыть");
    if(reset){
      updating=true;favorites=false;SetWindowTextW(get(Query),L"");folders();updating=false;
    }
    refresh(reset);if(h)focus(Query);
  }
  void edit(bool create){
    editing=true;adding=create;
    commands::Item item=create?commands::Item{group().empty()?L"Мои":group(),L"",L""}:store.items[selected];
    updating=true;
    SetWindowTextW(get(Cancel),L"Отмена");
    SetWindowTextW(get(Title),item.title.c_str());SetWindowTextW(get(Group),item.group.c_str());
    SetWindowTextW(get(Pattern),item.pattern.c_str());
    updating=false;
    arrange();if(!h)return;
    notice(L"До двух параметров вида {name}. Для скобок используйте {{ и }}.");
    focus(Title);
  }
  bool save(const commands::Items& next){
    S error;
    if(store.save(next,error))return true;
    notice(error,true);return false;
  }
  void commit(){
    commands::Item item{read(Group),read(Title),read(Pattern),!adding && store.items[selected].favorite};
    S error;
    if(!commands::valid(item,error)){notice(error,true);return;}
    auto next=store.items;
    if(adding)next.insert(next.begin(),item);else next[selected]=item;
    if(!save(next))return;
    if(adding)selected=0;
    catalog(true);
  }
  void remove(){
    S question=L"Удалить команду «"+store.items[selected].title+L"»?";
    // The confirmation pumps owner messages. A lock/session change can
    // dismiss the entire palette while MessageBox is still on the stack.
    busy=true;
    int answer=MessageBoxW(h,question.c_str(),L"Библиотека команд",MB_YESNO|MB_DEFBUTTON2|MB_ICONWARNING);
    busy=false;
    if(answer!=IDYES || !h || closing)return;
    auto next=store.items;next.erase(next.begin()+selected);
    if(save(next)){selected=-1;catalog(true);}
  }
  void insert(){
    S out,error;
    // Never use the preview as the source, or replace it and insert unseen
    // text in a single action. Recheck the target in the parent's guard.
    int row=int(send(List,LB_GETCURSEL));
    if(size_t(row)>=rows.size() || rows[row]!=selected){choose(row);return;}
    if(!render(out,error) || out!=read(Preview)){preview();return;}
    commands::Store fresh;
    if(!fresh.load(error) || !std::equal(store.items.begin(),store.items.end(),fresh.items.begin(),fresh.items.end(),
       [](const commands::Item& a,const commands::Item& b){
         return a.group==b.group && a.title==b.title && a.pattern==b.pattern && a.favorite==b.favorite;
       })){
      notice(error.empty()?L"Библиотека изменилась. Откройте её заново.":error,true);return;
    }
    busy=true;
    bool ok=target && !tabs.empty() && cur()==target && insertCommand(target,out);
    busy=false;
    if(!h)return;
    if(ok)close();else notice(L"Не удалось вставить команду в этот сеанс",true);
  }
  void action(int id){
    if(!h || busy || closing || !usable(id))return;
    if(id==Cancel){if(editing)catalog(false);else close();return;}
    if(!loadError.empty())return;
    if(editing){
      if(id==Save)commit();
      if(id==DeleteItem && !adding && hasItem())remove();
      return;
    }
    if(id==Add){edit(true);return;}
    if(id==All || id==FavFilter){favorites=id==FavFilter && !favorites;refresh();return;}
    if(!hasItem())return;
    switch(id){
    case Query:case List:focus(names.empty()?Insert:First);break;
    case Star:{
      auto next=store.items;next[selected].favorite=!next[selected].favorite;
      if(save(next)){refresh();if(h && !hasItem())focus(Query);}
      break;}
    case Edit:edit(false);break;
    case Insert:insert();break;
    }
  }
  bool key(HWND source,WPARAM vk,LPARAM flags){
    if(closing || busy)return true;
    int id=source==h?Query:GetDlgCtrlID(source);
    if(id==Folder && send(Folder,CB_GETDROPPEDSTATE) && (vk==VK_RETURN || vk==VK_ESCAPE))return false;
    if(vk==VK_ESCAPE || vk==VK_RETURN){
      if(flags&(1L<<30))return true;
      if(vk==VK_ESCAPE)action(Cancel);
      else if(id==First && names.size()==2)focus(Second);
      else if(id==First || id==Second || id==Preview)focus(Insert);
      else if(id>=Title && id<=Pattern)focus(id+1);
      else if(id==Folder)send(Folder,CB_SHOWDROPDOWN,TRUE);
      else action(id);
      return true;
    }
    if(vk==VK_TAB){
      HWND next=GetNextDlgTabItem(h,source==h?nullptr:source,GetKeyState(VK_SHIFT)<0);
      if(next)focus(GetDlgCtrlID(next));
      return true;
    }
    if(id==Query && (vk==VK_UP || vk==VK_DOWN)){
      if(!rows.empty()){
        int row=std::clamp(int(send(List,LB_GETCURSEL))+(vk==VK_UP?-1:1),0,int(rows.size())-1);
        send(List,LB_SETCURSEL,row);choose(row);
      }
      return true;
    }
    if(vk=='A' && GetKeyState(VK_CONTROL)<0 && (input(id) || id==Query || id==Preview || id==Status)){
      send(id,EM_SETSEL,0,-1);return true;
    }
    return false;
  }

  void changed(int id){
    if(updating || busy || closing || !h)return;
    if(editing){
      if(id<Title || id>Pattern)return;
      if(!singleLine(read(id)))notice(L"Введите текст в одну строку",true);
      else if(problem)notice(L"До двух параметров вида {name}. Для скобок используйте {{ и }}.");
    }else if(id==Query || id==Folder)refresh();
    else if(id==First || id==Second)preview();
    else if(id==List)choose(int(send(List,LB_GETCURSEL)));
  }
  void rounded(HDC dc,RECT r,COLORREF color,COLORREF border)const{
    auto oldPen=SelectObject(dc,GetStockObject(DC_PEN));
    auto oldBrush=SelectObject(dc,GetStockObject(DC_BRUSH));
    SetDCPenColor(dc,border);SetDCBrushColor(dc,color);
    RoundRect(dc,r.left,r.top,r.right,r.bottom,px(7),px(7));
    SelectObject(dc,oldBrush);SelectObject(dc,oldPen);
  }
  void paint(HDC dc){
    RECT r{};GetClientRect(h,&r);fill(dc,r,panel);frame(dc,r,RGB(65,83,108));
    if(editing && boxes[3].top>px(30))
      text(dc,{px(12),0,r.right-px(12),px(35)},strong,adding?L"Новая команда":L"Изменить команду",ink);
    for(int i=0;i<6;++i){
      auto b=boxes[i];if(IsRectEmpty(&b))continue;
      rounded(dc,b,field,GetFocus()==get(boxId[i])?accent:RGB(64,80,106));
      if(i==0){
        text(dc,{b.left+px(3),b.top,b.left+px(28),b.bottom},icons,L"\xe721",secondary,DT_CENTER);
      }else{
        RECT label{px(12),b.top,b.left-px(4),b.bottom};
        if(i==2)label.left=b.left-px(39);
        if(i<3 && size_t(i)>names.size())continue;
        S value=i<3?commands::label(names[visualIndex(names,i-1)]):i==3?L"Название":i==4?L"Папка":L"Шаблон";
        text(dc,label,caption,value,secondary);
      }
    }
    if(!editing && loadError.empty()){
      RECT list{};GetWindowRect(get(List),&list);MapWindowPoints(nullptr,h,(POINT*)&list,2);
      InflateRect(&list,0,1);frame(dc,list,edge);
    }
  }
  void star(HDC dc,RECT r,bool on)const{
    text(dc,r,icons,on?L"\xe735":L"\xe734",on?RGB(245,199,126):secondary,DT_CENTER);
  }
  void draw(const DRAWITEMSTRUCT& d){
    RECT r=d.rcItem;HDC dc=d.hDC;int id=int(d.CtlID);
    if(id==List){
      bool on=(d.itemState&ODS_SELECTED)!=0;
      fill(dc,r,on?RGB(35,62,65):RGB(18,25,40));
      if(d.itemID>=rows.size())return;
      auto& item=store.items[rows[d.itemID]];
      star(dc,{r.left+px(5),r.top,r.left+px(36),r.bottom},item.favorite);
      int split=r.right-std::min(px(130),int(r.right-r.left)/3);
      text(dc,{r.left+px(40),r.top,split-px(6),r.bottom},on?strong:normal,item.title,on?RGB(140,236,202):ink);
      text(dc,{split,r.top,r.right-px(9),r.bottom},caption,item.group,secondary,DT_RIGHT);
      if(on && GetFocus()==d.hwndItem)frame(dc,r,accent);
      return;
    }
    bool primary=id==Insert || id==Save,hot=hover==d.hwndItem || (d.itemState&ODS_SELECTED);
    bool on=(id==All && !favorites) || (id==FavFilter && favorites),disabled=d.itemState&ODS_DISABLED;
    COLORREF back=disabled?workspace_ui::selection:primary?(hot?RGB(137,236,203):accent):
                  on?RGB(29,57,58):hot?workspace_ui::selection:panel;
    COLORREF fg=disabled?secondary:primary?RGB(14,32,37):id==DeleteItem?danger:on||id==Add?accent:
                id==Edit||id==Cancel?secondary:ink;
    fill(dc,r,panel);rounded(dc,r,back,back);
    if(GetFocus()==d.hwndItem){RECT focus=r;InflateRect(&focus,-2,-2);frame(dc,focus,primary?field:accent);}
    if(id==Star){star(dc,r,hasItem() && store.items[selected].favorite);return;}
    if(id==Cancel && !editing){text(dc,r,icons,L"\xe711",fg,DT_CENTER);return;}
    if(id==Add || id==FavFilter || id==Edit){
      bool iconOnly=r.right<px(45);
      RECT icon=r;if(!iconOnly)icon.right=px(23);
      text(dc,icon,icons,id==Add?L"\xe710":id==Edit?L"\xe70f":L"\xe734",fg,DT_CENTER);
      if(iconOnly)return;
      r.left=icon.right;r.right-=px(3);
    }
    text(dc,r,primary?strong:caption,read(id),fg,DT_CENTER);
  }
};
// No owner commands are intercepted here. In particular a lock command must
// reach the terminal even while the disabled owner has a confirmation open.
static LRESULT CALLBACK ownerProc(HWND h,UINT m,WPARAM w,LPARAM l,UINT_PTR id,DWORD_PTR){
  LRESULT result=DefSubclassProc(h,m,w,l);
  auto p=current;
  if(p && id==UINT_PTR(p->h) && (m==WM_MOVE || m==WM_DPICHANGED))p->arrange(true);
  return result;
}
static LRESULT CALLBACK childProc(HWND c,UINT m,WPARAM w,LPARAM l,UINT_PTR ctrl,DWORD_PTR){
  auto p=current;
  if(!p || !p->h || p->closing || GetParent(c)!=p->h)return DefSubclassProc(c,m,w,l);
  int id=int(ctrl);
  if(m==WM_KEYDOWN && p->key(c,w,l))return 0;
  if(m==WM_CHAR && (w==VK_RETURN || w==VK_ESCAPE || w==VK_TAB))return 0;
  // The classic combo ignores DarkMode_CFD for its closed face. Leave the
  // actual dropdown, hit testing, notifications and keyboard handling native.
  if(id==Folder && m==WM_PAINT){
    PAINTSTRUCT ps{};HDC dc=BeginPaint(c,&ps);RECT r{};GetClientRect(c,&r);
    fill(dc,r,panel);p->rounded(dc,r,panel,GetFocus()==c?accent:edge);
    RECT arrow=r;arrow.left=r.right-p->px(21);
    text(dc,arrow,p->icons,L"\xe70d",secondary,DT_CENTER);
    r.left+=p->px(8);r.right=arrow.left;
    S value=p->group();text(dc,r,p->caption,value.empty()?L"Все папки":value,ink);
    EndPaint(c,&ps);return 0;
  }
  if(id==Query && m==WM_PAINT && !GetWindowTextLengthW(c)){
    auto result=DefSubclassProc(c,m,w,l);
    RECT r{};GetClientRect(c,&r);HDC dc=GetDC(c);r.left+=p->px(2);
    text(dc,r,p->normal,L"Поиск по названию или команде",secondary);ReleaseDC(c,dc);
    return result;
  }
  // Multiline EDIT omits EN_CHANGE for WM_SETTEXT (including accessibility
  // clients). Keep validation synchronous with both typed and replaced text.
  if(m==WM_SETTEXT && input(id)){
    auto result=DefSubclassProc(c,m,w,l);
    if(result)p->changed(id);
    return result;
  }
  if(id==List && (m==WM_LBUTTONDOWN || m==WM_LBUTTONUP)){
    LRESULT hit=SendMessageW(c,LB_ITEMFROMPOINT,0,l);
    RECT r{};POINT point{GET_X_LPARAM(l),GET_Y_LPARAM(l)};
    int row=LOWORD(hit);
    bool inside=!HIWORD(hit) && size_t(row)<p->rows.size() &&
       SendMessageW(c,LB_GETITEMRECT,row,LPARAM(&r))!=LB_ERR && PtInRect(&r,point);
    bool star=point.x<p->px(37);
    int code=inside?2*row+int(star):-1;
    if(m==WM_LBUTTONDOWN)p->pressed=code;
    else{
      bool clicked=inside && code==p->pressed;p->pressed=-1;
      LRESULT result=DefSubclassProc(c,m,w,l);
      if(clicked && p->h && size_t(row)<p->rows.size() && p->rows[row]==p->selected)
        p->action(star?Star:List);
      return result;
    }
  }
  if(id==List && (m==WM_CANCELMODE || m==WM_CAPTURECHANGED))p->pressed=-1;
  if(m==WM_MOUSEMOVE && p->hover!=c){
    TRACKMOUSEEVENT track{sizeof(track),TME_LEAVE,c,0};TrackMouseEvent(&track);
    p->hover=c;InvalidateRect(c,nullptr,FALSE);
  }
  if(m==WM_MOUSELEAVE){
    if(p->hover==c)p->hover=nullptr;
    InvalidateRect(c,nullptr,FALSE);
  }
  if(m==WM_SETFOCUS || m==WM_KILLFOCUS){
    InvalidateRect(c,nullptr,FALSE);InvalidateRect(p->h,nullptr,FALSE);
  }
  return DefSubclassProc(c,m,w,l);
}
static LRESULT CALLBACK proc(HWND h,UINT m,WPARAM w,LPARAM l){
  auto p=current;
  if(!p || h!=p->h)return DefWindowProcW(h,m,w,l);
  switch(m){
  case WM_ERASEBKGND:return TRUE;
  case WM_LBUTTONDOWN:
    for(int i=0;i<6;++i)
      if(PtInRect(&p->boxes[i],{GET_X_LPARAM(l),GET_Y_LPARAM(l)}))p->focus(p->boxId[i]);
    return 0;
  case WM_PAINT:{
    PAINTSTRUCT ps{};HDC dc=BeginPaint(h,&ps);p->paint(dc);EndPaint(h,&ps);return 0;}
  case WM_CTLCOLORLISTBOX:case WM_CTLCOLOREDIT:case WM_CTLCOLORSTATIC:{
    HDC dc=HDC(w);int id=GetDlgCtrlID(HWND(l));
    COLORREF back=id==Status || id==Preview?panel:id==List?RGB(18,25,40):field;
    SetTextColor(dc,id==Status?(p->problem?danger:secondary):ink);
    SetBkColor(dc,back);SetDCBrushColor(dc,back);return LRESULT(GetStockObject(DC_BRUSH));}
  case WM_MEASUREITEM:reinterpret_cast<MEASUREITEMSTRUCT*>(l)->itemHeight=p->px(30);return TRUE;
  case WM_DRAWITEM:p->draw(*reinterpret_cast<DRAWITEMSTRUCT*>(l));return TRUE;
  case WM_KEYDOWN:if(p->key(h,w,l))return 0;break;
  case WM_COMMAND:{
    int id=LOWORD(w),code=HIWORD(w);
    if(p->busy || p->closing || p->updating || !l || HWND(l)!=p->get(id))return 0;
    if(id==Folder)InvalidateRect(HWND(l),nullptr,FALSE);
    if((id==List && code==LBN_SELCHANGE) || (id==Folder && code==CBN_SELCHANGE) ||
       ((input(id) || id==Query) && code==EN_CHANGE))p->changed(id);
    else if(code==BN_CLICKED)p->action(id);
    return 0;}
  case WM_CLOSE:p->close();return 0;
  case WM_NCDESTROY:
    RemoveWindowSubclass(p->owner,ownerProc,UINT_PTR(h));
    p->closing=true;p->h=nullptr;p->unlock();current.reset();break;
  }
  return DefWindowProcW(h,m,w,l);
}

bool showing(){return current && current->h;}
void dismiss(){if(auto p=current)p->close();}
void open(HWND owner){
  if(current || tabs.empty() || !cur() || !IsWindowEnabled(owner))return;
  WNDCLASSW wc{};wc.hInstance=GetModuleHandleW(nullptr);wc.lpfnWndProc=proc;
  wc.lpszClassName=cls;wc.hCursor=LoadCursorW(nullptr,IDC_ARROW);
  if(!RegisterClassW(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS)return;
  auto p=std::make_shared<Palette>();p->owner=owner;p->target=cur();p->dpi=int(GetDpiForWindow(owner));
  p->h=CreateWindowExW(WS_EX_TOOLWINDOW,cls,L"Библиотека команд",WS_POPUP|WS_CLIPCHILDREN,
                       0,0,0,0,owner,nullptr,wc.hInstance,nullptr);
  if(!p->h)return;
  current=p;
  if(!p->controls()){p->close();return;}
  if(!p->store.load(p->loadError)){
    p->store.items.clear();
    if(p->loadError.empty())p->loadError=L"Не удалось открыть библиотеку команд";
    for(int id:{Query,List,Folder,All,FavFilter,Add})EnableWindow(p->get(id),FALSE);
  }
  p->folders();p->refresh(true);
  if(!p->h)return;
  p->locked=true;EnableWindow(owner,FALSE);
  if(!p->h)return;
  ShowWindow(p->h,SW_SHOWNA);SetActiveWindow(p->h);p->focus(p->loadError.empty()?Query:Cancel);
}
bool filter(MSG& msg){
  if(msg.message<WM_KEYFIRST || msg.message>WM_KEYLAST)return false;
  auto p=current;
  bool inside=p && p->h && (msg.hwnd==p->h || IsChild(p->h,msg.hwnd));
  if(keysDown.consume(msg.message,msg.wParam,msg.lParam,inside))return true;
  if(!inside)return p && msg.hwnd==p->owner;
  return msg.message==WM_KEYDOWN && p->key(msg.hwnd,msg.wParam,msg.lParam);
}
} // namespace commands_ui
