// Included in window.cpp after spaces. One transient, owned popup; no nested
// message loop and no changes to terminal layout or the tab strip.
#include <commctrl.h>
#include <memory>

namespace workspace_ui {
constexpr wchar_t windowClass[] = L"VulporynWorkspaces";
enum Control {
  List = 4101, Preview, Compact, Wide, NewSet, Name, Save, Add, DeleteSet,
  Back, Confirm, Close, Notice
};
enum class View { Browse, Detail, Naming, Removing };
constexpr COLORREF panel = RGB(25,34,53), ink = RGB(220,227,242),
    secondary = RGB(168,184,206), accent = RGB(92,222,178), field = RGB(16,20,33),
    edge = RGB(55,70,93), selection = RGB(36,54,74), danger = RGB(255,154,165);

struct Panel;
// A restore confirmation can pump messages, including destruction of the owner.
// Keep the model alive on the calling stack, not just for the HWND's lifetime.
static std::shared_ptr<Panel> current;
static LRESULT CALLBACK childProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
static LRESULT CALLBACK ownerProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);

static void fill(HDC dc, RECT r, COLORREF color) {
  SetDCBrushColor(dc,color);
  FillRect(dc,&r,HBRUSH(GetStockObject(DC_BRUSH)));
}
static void frame(HDC dc, RECT r, COLORREF color) {
  SetDCBrushColor(dc,color);
  FrameRect(dc,&r,HBRUSH(GetStockObject(DC_BRUSH)));
}
static void text(HDC dc, RECT r, HFONT font, const std::wstring& value,
                 COLORREF color, UINT align=DT_LEFT) {
  auto old=SelectObject(dc,font);
  SetTextColor(dc,color);
  SetBkMode(dc,TRANSPARENT);
  DrawTextW(dc,value.c_str(),-1,&r,DT_SINGLELINE|DT_VCENTER|DT_NOPREFIX|DT_END_ELLIPSIS|align);
  SelectObject(dc,old);
}

struct Panel {
  HWND h{}, owner{}, hover{};
  spaces::Model model;
  View view=View::Browse;
  int index=-1, dpi=0, footer=0, heading=0;
  HFONT normal{}, strong{}, captionFont{};
  std::wstring error;
  bool busy=false, arranging=false, pressedRow=false, showHint=false;
  int hintY=0;

  ~Panel() { for(auto f:{normal,strong,captionFont}) if(f) DeleteObject(f); }
  HWND ctl(int id) const { return GetDlgItem(h,id); }
  int px(int dip) const { return MulDiv(dip,dpi,96); }
  bool valid() const { return index>=0 && index<int(model.items.size()); }
  bool browse() const { return view==View::Browse; }
  bool details() const { return valid() && (view==View::Detail || (browse() && model.wide)); }
  bool visible(int id) const { return (GetWindowLongW(ctl(id),GWL_STYLE)&WS_VISIBLE)!=0; }
  int preferred() const {
    if(view==View::Naming) return Name;
    if(view==View::Removing) return Back;
    if(view==View::Detail) return Add;
    return valid()?List:NewSet;
  }
  bool controls() {
    auto make=[&](int id,LPCWSTR cls,LPCWSTR label,DWORD style) {
      HWND c=CreateWindowExW(0,cls,label,WS_CHILD|WS_TABSTOP|style,0,0,0,0,h,
                             HMENU(INT_PTR(id)),GetModuleHandleW(nullptr),nullptr);
      return c && SetWindowSubclass(c,childProc,id,0);
    };
    auto button=[&](int id,LPCWSTR label){return make(id,L"BUTTON",label,BS_OWNERDRAW);};
    constexpr DWORD readOnly=ES_MULTILINE|ES_READONLY|ES_AUTOVSCROLL|WS_VSCROLL;
    if(!make(List,L"LISTBOX",L"Пространства",LBS_NOTIFY|LBS_OWNERDRAWFIXED|LBS_HASSTRINGS|
             LBS_NOINTEGRALHEIGHT|WS_VSCROLL) ||
       !make(Preview,L"EDIT",L"",readOnly) || !make(Name,L"EDIT",L"",ES_AUTOHSCROLL) ||
       !make(Notice,L"EDIT",L"",readOnly) || !button(NewSet,L"Сохранить текущее") ||
       !button(Back,L"Назад") || !button(Save,L"Сохранить") || !button(Add,L"Добавить") ||
       !button(DeleteSet,L"Удалить") || !button(Confirm,L"Удалить") ||
       !button(Compact,L"Быстрый список") || !button(Wide,L"Раскладка") ||
       !button(Close,L"Закрыть")) return false;
    SendMessageW(ctl(Name),EM_SETLIMITTEXT,64,0);
    return SetWindowSubclass(owner,ownerProc,UINT_PTR(h),0)!=FALSE;
  }
  void updateFonts(int next) {
    if(next==dpi && normal) return;
    dpi=next;
    auto font=[&](int size,int weight){
      return CreateFontW(-px(size),0,0,0,weight,FALSE,FALSE,FALSE,DEFAULT_CHARSET,
                         OUT_DEFAULT_PRECIS,CLIP_DEFAULT_PRECIS,CLEARTYPE_QUALITY,
                         DEFAULT_PITCH,L"Segoe UI");
    };
    HFONT old[]={normal,strong,captionFont};
    normal=font(14,FW_NORMAL); strong=font(14,FW_SEMIBOLD); captionFont=font(13,FW_NORMAL);
    for(int id=List;id<=Notice;++id)
      SendMessageW(ctl(id),WM_SETFONT,WPARAM(id==Notice?captionFont:normal),FALSE);
    SendMessageW(ctl(List),LB_SETITEMHEIGHT,0,px(36));
    for(auto f:old) if(f) DeleteObject(f);
  }
  void populate(int selected) {
    HWND list=ctl(List);
    SendMessageW(list,LB_RESETCONTENT,0,0);
    for(const auto& item:model.items) {
      if(SendMessageW(list,LB_ADDSTRING,0,LPARAM(item.name.c_str()))<0) {
        SendMessageW(list,LB_RESETCONTENT,0,0);
        error=L"Не удалось показать список пространств.";
        break;
      }
    }
    int count=int(SendMessageW(list,LB_GETCOUNT,0,0));
    index=count?std::clamp(selected,0,count-1):-1;
    SendMessageW(list,LB_SETCURSEL,index,0);
  }
  void describe() {
    std::wstring lines;
    if(view==View::Removing && valid()) {
      lines=L"Удалить «"+model.items[index].name+L"»?\r\nОткрытые вкладки останутся.";
    } else if(details()) {
      int n=0;
      for(const auto& tab:model.items[index].layout) {
        if(n) lines+=L"\r\n";
        lines+=std::to_wstring(++n)+L".  "+tab;
      }
    }
    SetWindowTextW(ctl(Preview),lines.c_str());
    SendMessageW(ctl(Preview),EM_SETSEL,0,0);
    SendMessageW(ctl(Preview),EM_SCROLLCARET,0,0);
    SetWindowTextW(ctl(Notice),error.c_str());
  }
  void arrange() {
    if(!h || arranging || IsIconic(owner)) return;
    arranging=true;
    updateFonts(int(GetDpiForWindow(owner)));
    RECT client{}; GetClientRect(owner,&client);
    POINT origin{}; ClientToScreen(owner,&origin);
    bool wide=model.wide, naming=view==View::Naming, removing=view==View::Removing;
    bool listing=browse() && valid(), detail=details(), issue=!error.empty();
    int y=px(int(barHeight)+(wide?0:8)), gap=wide?0:px(9);
    int width=std::min(px(wide?360:314),int(client.right)-2*gap);
    int available=int(client.bottom)-y;
    int wanted=naming?190:removing?182:detail?
        167+28*std::clamp(int(model.items[index].layout.size()),1,9):
        91+36*std::clamp(int(model.items.size()),1,8);
    wanted=std::max(150,wanted);
    if(issue) wanted+=52;
    int height=wide?available:std::min(px(wanted),std::max(px(172),available-px(40)));
    height=std::min(height,available);
    if(width<px(280) || height<px(150)) { arranging=false; return; }
    SetWindowPos(h,nullptr,origin.x+client.right-gap-width,origin.y+y,width,height,
                 SWP_NOZORDER|SWP_NOACTIVATE);
    auto place=[&](int id,bool show,int x,int topY,int w,int ht) {
      if(!show) { ShowWindow(ctl(id),SW_HIDE); return; }
      SetWindowPos(ctl(id),nullptr,x,topY,w,ht,SWP_NOZORDER|SWP_NOACTIVATE|SWP_SHOWWINDOW);
    };
    const int pad=px(7), inset=px(13), body=width-2*inset;
    footer=height-px(44);
    place(Close,true,width-px(36),px(4),px(30),px(30));
    place(Compact,!naming&&!removing,width-px(100),px(5),px(30),px(28));
    place(Wide,!naming&&!removing,width-px(70),px(5),px(30),px(28));
    int start=px(40), end=footer-px(5);
    if(issue) {
      // Keep at least a full row, a preview line, or the complete name field
      // above the scrollable error when the terminal is at its minimum size.
      int reserve=naming?px(90):listing && detail?px(101):px(78);
      int notice=std::clamp(end-reserve,px(18),px(50));
      end-=notice;
      place(Notice,true,inset,end,body,notice);
    } else ShowWindow(ctl(Notice),SW_HIDE);
    bool hint=detail && end-start>=px(listing?158:100);
    if(hint) end-=px(42);
    int room=end-start;
    int listHeight=detail?std::min(px(36)*std::min(7,int(model.items.size())),
                                  std::max(px(36),room/2)):room;

    place(List,listing,pad,start,width-2*pad,listHeight);
    if(listing && detail) start+=listHeight+px(3);
    heading=detail && end-start>=px(49)?start:0;
    if(heading) start+=px(25);
    place(Preview,detail||removing,inset,start,body,std::max(px(16),end-start));
    place(Name,naming,inset+px(5),px(61),body-px(10),px(21));
    int buttonY=footer+px(6), buttonH=px(32);
    place(NewSet,browse(),pad,buttonY,px(155),buttonH);
    place(Back,!browse(),pad,buttonY,px(78),buttonH);
    place(Add,detail,width-px(101),buttonY,px(94),buttonH);
    place(DeleteSet,detail,width-px(179),buttonY,px(75),buttonH);
    place(Save,naming,width-px(112),buttonY,px(105),buttonH);
    place(Confirm,removing,width-px(105),buttonY,px(98),buttonH);
    showHint=hint;
    hintY=end;
    RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN);
    arranging=false;
  }

  void change(View next,const std::wstring& problem={}) {
    view=next;
    error=problem;
    describe();
    arrange();
    SetFocus(ctl(preferred()));
  }
  void close(bool focusOwner=true) {
    if(!h || busy) return;
    DestroyWindow(h);
    if(focusOwner && IsWindow(owner) && IsWindowEnabled(owner)) {
      SetActiveWindow(owner);
      SetFocus(owner);
    }
  }
  void choose() {
    int n=int(SendMessageW(ctl(List),LB_GETCURSEL,0,0));
    if(n==index || n<0 || n>=int(model.items.size())) return;
    index=n;
    error.clear();
    describe();
    arrange();
  }
  void action(int id) {
    if(busy || !h) return;
    std::wstring problem;
    switch(id) {
    case Close: close(); return;
    case List:
      if(!browse() || !valid()) return;
      choose();
      if(!model.wide) change(View::Detail);
      else SetFocus(ctl(Add));
      return;
    case Compact: case Wide:
      if(!browse() && !details()) return;
      if(model.wide!=(id==Wide) && !spaces::setWide(model,id==Wide,problem)) {
        change(view,problem); return;
      }
      populate(index);
      change(View::Browse); return;
    case NewSet:
      if(!browse()) return;
      SetWindowTextW(ctl(Name),L"");
      change(View::Naming); return;
    case Back:
      change(view==View::Removing && !model.wide?View::Detail:View::Browse); return;
    case Save: {
      if(view!=View::Naming) return;
      wchar_t input[65]{};
      GetWindowTextW(ctl(Name),input,65);
      std::wstring name=input;
      auto begin=name.find_first_not_of(L" \t");
      if(begin==name.npos) { change(view,L"Введите название."); return; }
      name=name.substr(begin,name.find_last_not_of(L" \t")-begin+1);
      if(!spaces::save(model,name,problem)) {
        change(view,problem);
        SendMessageW(ctl(Name),EM_SETSEL,0,-1); return;
      }
      populate(int(model.items.size())-1);
      change(View::Browse); return;
    }
    case DeleteSet:
      if(valid() && (browse() || details())) change(View::Removing);
      return;
    case Confirm:
      if(view!=View::Removing || !valid()) return;
      if(!spaces::erase(model,index,problem)) { change(view,problem); return; }
      populate(index);
      change(View::Browse); return;
    case Add: {
      if(!details()) return;
      busy=true;
      EnableWindow(h,FALSE);
      bool ok=spaces::restore(owner,model,index,problem);
      if(!h) return;
      EnableWindow(h,TRUE);
      busy=false;
      if(ok) {
        close();
        if(!problem.empty() && IsWindow(owner))
          MessageBoxW(owner,problem.c_str(),L"Рабочие пространства",MB_OK|MB_ICONINFORMATION);
        return;
      }
      SetActiveWindow(h);
      change(view,problem); // Empty problem: SSH confirmation was cancelled.
      return;
    }
    }
  }
  bool key(HWND source,WPARAM vk,LPARAM flags) {
    if(busy) return true;
    int id=source==h?preferred():GetDlgCtrlID(source);
    if(vk==VK_TAB) {
      HWND next=GetNextDlgTabItem(h,source==h?nullptr:source,GetKeyState(VK_SHIFT)<0);
      if(next) SetFocus(next);
    } else if(vk==VK_ESCAPE) close();
    else if(vk==VK_RETURN) {
      if(!(flags&(1L<<30))) {
        if(id==Name) action(Save);
        else if(id==Preview) action(details()?Add:Back);
        else if(id==List && model.wide) action(Add);
        else action(id);
      }
    } else if(vk==VK_DELETE && (id==List || (details() && id==Preview))) action(DeleteSet);
    else if(vk==VK_LEFT && view==View::Detail) action(Back);
    else if(vk==VK_RIGHT && id==List) action(List);
    else if(id==Name && vk=='A' && GetKeyState(VK_CONTROL)<0) SendMessageW(source,EM_SETSEL,0,-1);
    else return false;
    return true;
  }
  void paint(HDC dc) {
    RECT r{}; GetClientRect(h,&r);
    int width=r.right, inset=px(13);
    fill(dc,r,panel);
    if(model.wide) fill(dc,{0,0,1,r.bottom},edge); else frame(dc,r,edge);
    bool naming=view==View::Naming, removing=view==View::Removing;
    text(dc,{inset,0,width-px(naming||removing?40:103),px(38)},strong,
         naming?L"Сохранить раскладку":removing?L"Удалить пространство":L"Рабочие пространства",ink);
    fill(dc,{1,footer,width-1,footer+1},edge);
    if(naming) {
      text(dc,{inset,px(35),width-inset,px(55)},captionFont,L"Название",secondary);
      RECT box{inset,px(56),width-inset,px(86)};
      fill(dc,box,field); frame(dc,box,GetFocus()==ctl(Name)?accent:edge);
      if(error.empty() && footer>=px(113))
        text(dc,{inset,px(89),width-inset,px(112)},captionFont,L"Без паролей, команд и вывода.",secondary);
    } else if(browse() && !valid() && error.empty()) {
      text(dc,{inset,px(39),width-inset,footer},normal,L"Нет сохранённых пространств",secondary,DT_CENTER);
    }
    if(heading && details()) {
      fill(dc,{1,heading,width-1,heading+1},edge);
      text(dc,{inset,heading,width-inset,heading+px(25)},strong,model.items[index].name,ink);
    }
    if(showHint) {
      text(dc,{inset,hintY,width-inset,hintY+px(19)},captionFont,L"Вкладки добавятся к текущим.",secondary);
      text(dc,{inset,hintY+px(19),width-inset,hintY+px(39)},captionFont,L"Вход по SSH — после подтверждения.",secondary);
    }
  }
  void draw(const DRAWITEMSTRUCT& d) {
    HDC dc=d.hDC; RECT r=d.rcItem;
    int id=int(d.CtlID);
    if(id==List) {
      if(d.itemID>=model.items.size()) return;
      const auto& item=model.items[d.itemID];
      bool selected=(d.itemState&ODS_SELECTED)!=0;
      fill(dc,r,selected?selection:panel);
      int x=r.left+px(8), y=(r.top+r.bottom-px(16))/2;
      RECT icon{x,y,x+px(22),y+px(16)};
      frame(dc,icon,accent);
      if(item.layout.size()>1) fill(dc,{x+px(12),y,x+px(12)+1,icon.bottom},accent);
      RECT label=r; label.left=x+px(33); label.right-=px(67);
      text(dc,label,normal,item.name,ink);
      RECT count=r; count.right-=px(7);
      text(dc,count,captionFont,std::to_wstring(item.layout.size())+L" вкл.",secondary,DT_RIGHT);
      if(selected && GetFocus()==d.hwndItem) frame(dc,r,accent);
      return;
    }
    bool mode=id==Compact || id==Wide, on=mode && model.wide==(id==Wide);
    bool hot=hover==d.hwndItem || (d.itemState&ODS_SELECTED);
    bool primary=id==Save || id==Add;
    COLORREF back=primary?(hot?RGB(128,239,203):accent):on?RGB(23,51,49):hot?selection:panel;
    COLORREF fg=primary?RGB(11,34,35):id==Confirm?danger:on||id==NewSet?accent:mode||id==Close?secondary:ink;
    fill(dc,r,panel);
    auto pen=SelectObject(dc,GetStockObject(DC_PEN));
    auto brushOld=SelectObject(dc,GetStockObject(DC_BRUSH));
    SetDCBrushColor(dc,back);
    SetDCPenColor(dc,on?RGB(51,120,101):mode?edge:back);
    RoundRect(dc,r.left,r.top,r.right,r.bottom,px(7),px(7));
    SelectObject(dc,brushOld); SelectObject(dc,pen);
    wchar_t label[64]{}; GetWindowTextW(d.hwndItem,label,64);
    text(dc,r,primary?strong:captionFont,id==Close?L"×":id==Compact?L"А":id==Wide?L"Б":
         id==NewSet?L"＋ Сохранить текущее":label,fg,DT_CENTER);
    if(GetFocus()==d.hwndItem) {
      InflateRect(&r,-2,-2); frame(dc,r,primary?field:accent);
    }
  }
};

static LRESULT CALLBACK childProc(HWND c,UINT m,WPARAM w,LPARAM l,UINT_PTR id,DWORD_PTR) {
  auto p=current;
  if(!p || GetParent(c)!=p->h) return DefSubclassProc(c,m,w,l);
  if(m==WM_KEYDOWN && p->key(c,w,l)) return 0;
  if(m==WM_CHAR && (w==VK_RETURN || w==VK_ESCAPE || w==VK_TAB)) return 0;
  if(id==List && m==WM_LBUTTONDOWN) p->pressedRow=true;
  if(id==List && (m==WM_CANCELMODE || m==WM_CAPTURECHANGED)) p->pressedRow=false;
  if(id==List && m==WM_LBUTTONUP && p->pressedRow) {
    p->pressedRow=false;
    LRESULT hit=SendMessageW(c,LB_ITEMFROMPOINT,0,l);
    RECT row{};
    bool inside=!HIWORD(hit) && SendMessageW(c,LB_GETITEMRECT,LOWORD(hit),LPARAM(&row))!=LB_ERR &&
                PtInRect(&row,{GET_X_LPARAM(l),GET_Y_LPARAM(l)});
    LRESULT result=DefSubclassProc(c,m,w,l);
    if(p->h && inside && !p->model.wide) p->action(List);
    return result;
  }
  if(id!=List && id!=Name && id!=Preview && id!=Notice) {
    if(m==WM_MOUSEMOVE && p->hover!=c) {
      TRACKMOUSEEVENT track{sizeof(track),TME_LEAVE,c,0};
      TrackMouseEvent(&track); p->hover=c; InvalidateRect(c,nullptr,FALSE);
    } else if(m==WM_MOUSELEAVE) {
      if(p->hover==c) p->hover=nullptr;
      InvalidateRect(c,nullptr,FALSE);
    }
  }
  if(m==WM_SETFOCUS || m==WM_KILLFOCUS) {
    InvalidateRect(c,nullptr,FALSE);
    if(id==Name) InvalidateRect(p->h,nullptr,FALSE);
  }
  return DefSubclassProc(c,m,w,l);
}

static LRESULT CALLBACK ownerProc(HWND h,UINT m,WPARAM w,LPARAM l,UINT_PTR id,DWORD_PTR) {
  auto result=DefSubclassProc(h,m,w,l);
  auto p=current;
  if(p && UINT_PTR(p->h)==id && (m==WM_MOVE || m==WM_SIZE || m==WM_DPICHANGED)) p->arrange();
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
    HDC dc=HDC(w);
    int id=GetDlgCtrlID(HWND(l));
    COLORREF bgColor=id==Name?field:panel;
    SetTextColor(dc,id==Notice?danger:ink); SetBkColor(dc,bgColor);
    SetDCBrushColor(dc,bgColor); return LRESULT(GetStockObject(DC_BRUSH));
  }
  case WM_MEASUREITEM: reinterpret_cast<MEASUREITEMSTRUCT*>(l)->itemHeight=p->px(36); return TRUE;
  case WM_DRAWITEM: p->draw(*reinterpret_cast<DRAWITEMSTRUCT*>(l)); return TRUE;
  case WM_KEYDOWN: if(p->key(h,w,l)) return 0; break;
  case WM_COMMAND: {
    int id=LOWORD(w);
    if(p->busy || !l || HWND(l)!=p->ctl(id)) return 0;
    if(id==List && HIWORD(w)==LBN_SELCHANGE) p->choose();
    else if(id==List && HIWORD(w)==LBN_DBLCLK) p->action(List);
    else if(HIWORD(w)==BN_CLICKED && p->visible(id)) p->action(id);
    return 0;
  }
  case WM_ACTIVATE:
    if(LOWORD(w)==WA_INACTIVE && HWND(l)==p->owner && !p->busy) PostMessageW(h,WM_APP,0,0);
    break;
  case WM_APP:
    if(GetActiveWindow()==p->owner) p->close(false);
    return 0;
  case WM_CLOSE: p->close(); return 0;
  case WM_NCDESTROY:
    RemoveWindowSubclass(p->owner,ownerProc,UINT_PTR(h));
    p->h=nullptr; current.reset(); break;
  }
  return DefWindowProcW(h,m,w,l);
}
} // namespace workspace_ui

static void showWorkspaces(HWND owner) {
  namespace ws=workspace_ui;
  if(auto existing=ws::current) {
    if(!existing->busy && existing->h) {
      SetActiveWindow(existing->h);
      SetFocus(existing->ctl(existing->preferred()));
    }
    return;
  }
  auto p=std::make_shared<ws::Panel>();
  p->owner=owner;
  if(!spaces::load(p->model,p->error)) {
    MessageBoxW(owner,p->error.c_str(),L"Рабочие пространства",MB_OK|MB_ICONWARNING);
    return;
  }
  WNDCLASSW wc{};
  wc.hInstance=GetModuleHandleW(nullptr); wc.lpfnWndProc=ws::popupProc;
  wc.lpszClassName=ws::windowClass; wc.hCursor=LoadCursorW(nullptr,IDC_ARROW);
  if(!RegisterClassW(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return;
  p->h=CreateWindowExW(WS_EX_TOOLWINDOW,wc.lpszClassName,L"Рабочие пространства",
                       WS_POPUP|WS_CLIPCHILDREN,0,0,0,0,owner,nullptr,wc.hInstance,nullptr);
  if(!p->h) return;
  ws::current=p;
  p->dpi=int(GetDpiForWindow(owner)); // WM_MEASUREITEM runs during list creation.
  if(!p->controls()) { DestroyWindow(p->h); return; }
  p->updateFonts(p->dpi);
  p->populate(0);
  p->describe();
  p->arrange();
  ShowWindow(p->h,SW_SHOW);
  SetActiveWindow(p->h);
  SetFocus(p->ctl(p->preferred()));
}
