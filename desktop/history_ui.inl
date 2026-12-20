// One transient picker on the focused SSH pane. No terminal write or command
// dispatch path: the editable field is the final destination of a selection.
extern "C" {
void *vp_bash_prepare(const Tab *);
const wchar_t *vp_bash_host(const void *);
bool vp_bash_start(void *);
int vp_bash_poll(void *);
int vp_bash_count(const void *);
const wchar_t *vp_bash_item(const void *, int);
void vp_bash_close(void *);
int vp_hint_count(const void *ctx, int flags);
const wchar_t *vp_hint_item(const void *ctx, int flags, int index, int field);
}
namespace history_ui {
using namespace workspace_ui;
using monitor_ui::px;
constexpr UINT Open = 50032;
enum Id { Root = 4550, Allow, Cancel, Draft, Rows, Status, Host, Count, More, Ghost };
enum class Phase { Ask, Reading, Ready, Error };
static HWND box = nullptr;
static Tab *source = nullptr;
static void *session = nullptr;
static HFONT font = nullptr;
static Phase phase;
static bool updating = false;
// 50032 retains the original Bash-only recency ordering and consent flow.
// 50033 never changes a shell line; both views share one editable draft.
static bool hints = false, details = false, expanded = false, granted = false;
static bool failed = false, listFits = false;
static int draftX, draftY, draftWidth, anchorX, anchorY;
static bool compact() { return hints && !details && phase==Phase::Ready; }
static int flags() { return hint_settings::options.flags(granted); }
static const wchar_t *item(int i) {
  return hints ? vp_hint_item(session,flags(),i,0) : vp_bash_item(session,i);
}
constexpr bool prefix(const wchar_t *s,const wchar_t *query,int len,int minimum) {
  if (len<minimum) return false;
  for (int i=0;i<len;++i) if (!s[i] || s[i]!=query[i]) return false;
  return s[len]!=0;
}
static HWND control(int id) { return GetDlgItem(box, id); }
static LRESULT list(UINT msg, WPARAM w=0, LPARAM l=0) {
  return SendMessageW(control(Rows), msg, w, l);
}
static void dismiss() {
  if (!box) return;
  HWND owner = GetParent(box);
  bool focused = IsChild(box,GetFocus()) || GetFocus()==box;
  updating=true;
  if (auto edit=control(Draft)) {
    SetWindowTextW(edit,L"");
    SendMessageW(edit,EM_EMPTYUNDOBUFFER,0,0);
  }
  if (auto ghost=control(Ghost)) SetWindowTextW(ghost,L"");
  DestroyWindow(box);
  updating=false;
  if (focused && IsWindow(owner) && IsWindowEnabled(owner)) SetFocus(owner);
  if (IsWindow(owner)) InvalidateRect(owner,nullptr,FALSE);
}
static bool samePane() {
  return box && !tabs.empty() && cur()==source && !tabInputLocked(source) && !stopped(source) &&
         (!hints || hint_settings::eligible());
}
static void status(const wchar_t *s) { SetWindowTextW(control(Status),s); }
static void place(int id,int x,int y,int width,int height,bool show=true) {
  SetWindowPos(control(id),nullptr,x,y,width,height,SWP_NOACTIVATE|SWP_NOZORDER|(show?SWP_SHOWWINDOW:SWP_HIDEWINDOW));
}
static void hideSuffix() {
  ShowWindow(control(Count),SW_HIDE);
  ShowWindow(control(Ghost),SW_HIDE);
  SetWindowTextW(control(Ghost),L"");
}
static bool atEnd() {
  HWND edit=control(Draft);
  DWORD a=0,b=0;
  SendMessageW(edit,EM_GETSEL,WPARAM(&a),LPARAM(&b));
  return a==b && int(b)==GetWindowTextLengthW(edit);
}
static void suffix() {
  hideSuffix();
  if (!compact() || expanded || !atEnd() || !samePane()) return;
  int count=int(list(LB_GETCOUNT));
  if (count<=0) return;
  auto edit=control(Draft);
  int len=GetWindowTextLengthW(edit);
  auto s=item(int(list(LB_GETITEMDATA,0)));
  if (!s || len<hint_settings::options.minimum || int(wcslen(s))<=len ||
      SendMessageW(edit,EM_GETFIRSTVISIBLELINE,0,0)!=0) return;
  auto dc=GetDC(edit);
  auto old=SelectObject(dc,font);
  SIZE typed{}, tail{};
  bool measured=GetTextExtentPoint32W(dc,s,len,&typed) &&
                GetTextExtentPoint32W(dc,s+len,int(wcslen(s))-len,&tail);
  SelectObject(dc,old);
  ReleaseDC(edit,dc);
  int x=int(typed.cx)+px(2), width=int(tail.cx)+px(2);
  if (!measured || x+width>draftWidth) return; // never accept an invisible tail
  SetWindowTextW(control(Ghost),s+len);
  SetWindowPos(control(Ghost),HWND_TOP,draftX+x,draftY,width,px(20),SWP_NOACTIVATE|SWP_SHOWWINDOW);
  int btn=px(suggest_ui::countWidth(count));
  if (listFits && hint_settings::options.showCount && x+width+px(6)+btn<=draftWidth) {
    SetWindowTextW(control(Count),(std::to_wstring(count)+L" ⌄").c_str());
    SetWindowPos(control(Count),HWND_TOP,draftX+x+width+px(6),draftY-px(3),btn,px(23),SWP_NOACTIVATE|SWP_SHOWWINDOW);
  }
}
// Only the renderer's cursor bit is used for placement. No terminal text is
// consulted for matching or as a substitute for an authenticated editor hook.
static void anchor() {
  if (!box || !hints || !samePane()) return;
  auto pane=area(tabs[active],tabs[active].second);
  int row=pane.ny()-1, col=0;
  size_t len=0;
  const auto *grid=cells(source,&len);
  if (grid && len==size_t(pane.nx()*pane.ny()))
    for (size_t i=0;i<len;++i) if (grid[i].flags&1) {
      row=int(i/pane.nx()); col=int(i%pane.nx()); break;
    }
  anchorX=px(pane.x+left+col*cw);
  anchorY=px(pane.y+top-barHeight+row*ch);
}
constexpr int visibleRows(int n,int room,int pitch) {
  return std::max(0,std::min({n,5,room/pitch}));
}
static void arrangeLine() {
  auto pane=area(tabs[active],tabs[active].second);
  const int margin=px(4), x0=px(pane.x)+margin, y0=px(pane.y)+margin;
  const int x1=px(pane.x+pane.w)-margin, y1=px(pane.y+pane.h)-margin;
  const int w=std::min(px(564),x1-x0), line=px(36), pitch=px(26);
  if (w<px(144) || y1-y0<line) return dismiss();
  const bool narrow=w<px(336);
  const int label=narrow?px(51):px(81), more=narrow?px(23):px(92);
  const int x=std::clamp(anchorX-label,x0,x1-w);
  const int below=anchorY+px(ch)+margin, above=anchorY-margin;
  const bool up=above-y0>y1-below;
  const int room=std::clamp(up?above-y0:y1-below,line,y1-y0)-line;
  listFits=room>=pitch;
  if (!listFits) expanded=false;
  const int n=int(list(LB_GETCOUNT));
  const bool notice=expanded || failed || (granted && !vp_bash_count(session));
  // In a short split drop the footer before dropping the only selectable row.
  const int reserve=expanded && n>0?pitch:0;
  const int footer=notice && room>=reserve+px(21)?px(21):0;
  const int visible=expanded?visibleRows(n,room-footer,pitch):0;
  const int extra=visible*pitch+footer, h=line+extra;
  const int y=std::clamp(up?above-h:below,y0,y1-h);
  const int dy=up?extra:0;
  SetWindowPos(box,HWND_TOP,x,y,w,h,SWP_NOACTIVATE);
  ShowWindow(control(Host),SW_HIDE);
  ShowWindow(control(Allow),SW_HIDE);
  SetWindowTextW(control(Cancel),L"×");
  SetWindowTextW(control(More),narrow?L"…":L"Подробнее…");
  place(Cancel,w-px(28),dy+px(5),px(23),px(26));
  place(More,w-px(31)-more,dy+px(5),more,px(26));
  draftX=label; draftY=dy+px(10); draftWidth=w-label-more-px(42);
  place(Draft,draftX,draftY,draftWidth,px(20));
  place(Rows,margin,up?0:line,w-2*margin,visible*pitch,visible>0);
  if (visible && list(LB_GETCURSEL)==0) list(LB_SETTOPINDEX,0);
  place(Status,px(8),(up?0:line)+visible*pitch,w-px(16),footer,footer>0);
  suffix();
  InvalidateRect(box,nullptr,FALSE);
}
static void arrange() {
  if (!box) return;
  if (!samePane()) return dismiss();
  if (compact()) return arrangeLine();
  hideSuffix();
  int w=std::min(px(556),px(W-16));
  bool ready=phase==Phase::Ready, ask=phase==Phase::Ask;
  int h=std::min(px(ready?322.f:174.f),px(H-barHeight-8));
  if (w<px(350) || h<px(158)) return dismiss();
  int pad=px(14), inner=w-2*pad, action=h-px(40);
  SetWindowPos(box,HWND_TOP,(px(W)-w)/2,px(barHeight)+(px(H-barHeight)-h)/2,w,h,SWP_NOACTIVATE);
  place(Host,pad,px(10),inner,px(21));
  place(Status,pad,ready?action+px(4):px(40),ready?inner-px(hints?211.f:117.f):inner,ready?px(28):action-px(42));
  place(Allow,w-pad-px(167),action,px(167),px(29),ask);
  place(Cancel,w-pad-px(106)-(ask?px(175):0),action,px(106),px(29));
  place(More,w-pad-px(200),action,px(86),px(29),hints && ready);
  place(Draft,pad+px(6),px(40),inner-px(12),px(21),ready);
  place(Rows,pad,px(72),inner,action-px(78),ready);
  InvalidateRect(box,nullptr,FALSE);
}
static void relayout() {
  anchor();
  arrange();
}
static void search() {
  if (updating || phase!=Phase::Ready || !samePane()) return;
  wchar_t query[513]{};
  int len=GetWindowTextW(control(Draft),query,513);
  bool redraw=IsWindowVisible(control(Rows))!=FALSE;
  if (redraw) list(WM_SETREDRAW,FALSE);
  list(LB_RESETCONTENT);
  int n=hints?vp_hint_count(session,flags()):vp_bash_count(session);
  const bool enough=!compact() || len>=hint_settings::options.minimum;
  for(int i=0;enough && i<n;++i) {
    const auto *s=item(i);
    if (!s || !*s) continue;
    bool match=compact()?prefix(s,query,len,hint_settings::options.minimum)
                        :(!len || FindStringOrdinal(FIND_FROMSTART,s,-1,query,len,TRUE)>=0);
    if (match) list(LB_ADDSTRING,0,i); // owner-drawn, indices only
  }
  SecureZeroMemory(query,sizeof(query));
  bool hits=list(LB_GETCOUNT)>0;
  if (hits) list(LB_SETCURSEL,0);
  if (redraw) list(WM_SETREDRAW,TRUE);
  InvalidateRect(control(Rows),nullptr,TRUE);
  if (failed) status(L"История недоступна · только справочник");
  else if (granted && !vp_bash_count(session)) status(L"В истории нет подходящих команд");
  else if (compact() && len<hint_settings::options.minimum)
    status((L"Минимум символов: "+std::to_wstring(hint_settings::options.minimum)).c_str());
  else status(!n?L"Нет подходящих команд":!hits?L"Нет совпадений":L"↑ ↓  Выбор    Tab  В черновик    Esc  Закрыть");
  if (compact()) arrange();
}
static void openList() {
  if (!compact() || !samePane() || !listFits) return;
  SetFocus(control(Draft));
  expanded=true;
  search();
}
static void more() {
  if (!hints || !samePane() || phase!=Phase::Ready) return;
  expanded=false;
  details=!details;
  list(LB_RESETCONTENT);
  SetWindowTextW(control(More),L"В строку");
  SetWindowTextW(control(Cancel),L"Закрыть");
  SendMessageW(control(Draft),EM_SETCUEBANNER,TRUE,
               LPARAM(details?L"Черновик · введите часть команды":L"Введите команду"));
  arrange();
  if (!box) return;
  search();
  if (box) SetFocus(control(Draft));
}
static void accept(bool right=false) {
  if (!samePane() || phase!=Phase::Ready) return;
  if (session) {
    int rc=vp_bash_poll(session);
    if (rc==-1 || ((!hints || granted) && rc!=1)) return dismiss();
  }
  if (right) {
    if (!compact() || expanded || !atEnd() || !IsWindowVisible(control(Ghost))) return;
  } else if (!IsWindowVisible(control(Rows))) return;
  int row=right?0:int(list(LB_GETCURSEL));
  if (row<0 || row>=list(LB_GETCOUNT)) return;
  const auto *s=item(int(list(LB_GETITEMDATA,row)));
  if (!s || !*s) return;
  updating=true;
  HWND draft=control(Draft);
  SetWindowTextW(draft,s);
  SendMessageW(draft,EM_EMPTYUNDOBUFFER,0,0);
  SendMessageW(draft,EM_SETSEL,wcslen(s),wcslen(s));
  SendMessageW(draft,EM_SCROLLCARET,0,0);
  SetFocus(draft);
  updating=false;
  status(L"В черновике. Команда не запускалась.");
  if (compact()) {
    expanded=false;
    list(LB_RESETCONTENT);
    arrange();
  }
}
static void ready(bool history) {
  phase=Phase::Ready;
  granted=history;
  SetWindowTextW(control(Cancel),L"Отключить");
  arrange();
  if (!box) return;
  search();
  if (box && (GetFocus()==control(Cancel) || GetFocus()==control(Allow))) SetFocus(control(Draft));
}
static void unavailable() {
  if (hints && hint_settings::options.popular) {
    failed=true;
    return ready(false);
  }
  phase=Phase::Error;
  status(L"История недоступна. Проверьте подключение, доступ к ~/.bash_history и размер файла (до 64 КиБ). Нужен Python 3 на сервере.");
  SetWindowTextW(control(Cancel),L"Закрыть");
  arrange();
}
static void allow() {
  if (phase!=Phase::Ask || !samePane()) return;
  phase=Phase::Reading;
  SetFocus(control(Cancel));
  if (!vp_bash_start(session)) return unavailable();
  status(L"Читаю ~/.bash_history по отдельному SSH-подключению…");
  SetWindowTextW(control(Cancel),L"Отмена");
  arrange();
}
static void tick() {
  if (!samePane()) return dismiss();
  if (!session) return;
  int rc=vp_bash_poll(session);
  if (rc==-1) return dismiss();
  if (phase!=Phase::Reading) return;
  if (rc<0) return unavailable();
  if (rc) ready(true);
}
static LRESULT CALLBACK draftProc(HWND h,UINT msg,WPARAM w,LPARAM l,UINT_PTR,DWORD_PTR) {
  auto result=DefSubclassProc(h,msg,w,l);
  if (box && !updating && compact()) {
    if (msg==WM_SETTEXT) {
      int n=GetWindowTextLengthW(h);
      SendMessageW(h,EM_SETSEL,n,n);
    } else if (msg==EM_SETSEL || msg==WM_KEYDOWN || msg==WM_CHAR || msg==WM_LBUTTONDOWN ||
               msg==WM_LBUTTONUP || msg==WM_CUT || msg==WM_PASTE || msg==WM_UNDO ||
               (msg==WM_MOUSEMOVE && (w&MK_LBUTTON))) suffix();
  }
  return result;
}
static LRESULT CALLBACK picker(HWND h,UINT msg,WPARAM w,LPARAM l) {
  if (box!=h) return DefWindowProcW(h,msg,w,l);
  switch(msg) {
  case WM_TIMER: tick();return 0;
  case WM_COMMAND:
    if (!l || HWND(l)!=control(LOWORD(w))) return 0;
    if (LOWORD(w)==Allow && HIWORD(w)==BN_CLICKED) allow();
    else if (LOWORD(w)==Cancel && HIWORD(w)==BN_CLICKED) {
      if (hints && phase==Phase::Ask && hint_settings::options.popular) ready(false);
      else dismiss();
    }
    else if (LOWORD(w)==Count && HIWORD(w)==BN_CLICKED) openList();
    else if (LOWORD(w)==More && HIWORD(w)==BN_CLICKED) more();
    else if (LOWORD(w)==Draft && HIWORD(w)==EN_CHANGE) search();
    else if (LOWORD(w)==Rows && HIWORD(w)==LBN_SELCHANGE) accept();
    return 0;
  case WM_CTLCOLORSTATIC:case WM_CTLCOLOREDIT:case WM_CTLCOLORLISTBOX: {
    auto dc=HDC(w);
    bool ghost=HWND(l)==control(Ghost);
    auto bgColor=msg==WM_CTLCOLORSTATIC && !ghost?workspace_ui::panel:workspace_ui::field;
    SetTextColor(dc,ghost?RGB(151,165,188):HWND(l)==control(Host)?accent:HWND(l)==control(Status)?secondary:ink);
    SetBkColor(dc,bgColor);SetDCBrushColor(dc,bgColor);
    return LRESULT(GetStockObject(DC_BRUSH));
  }
  case WM_ERASEBKGND:return TRUE;
  case WM_PAINT:case WM_PRINTCLIENT: {
    PAINTSTRUCT ps{};auto dc=msg==WM_PAINT?BeginPaint(h,&ps):HDC(w);
    RECT r;GetClientRect(h,&r);fill(dc,r,workspace_ui::panel);frame(dc,r,edge);
    if (compact()) {
      RECT edit{draftX-px(5),draftY-px(5),draftX+draftWidth+px(5),draftY+px(21)};
      fill(dc,edit,field);frame(dc,edit,edge);
      RECT label{px(6),edit.top,edit.left-px(3),edit.bottom};
      text(dc,label,font,draftX<px(70)?L"Черн.":L"Черновик",accent);
    } else if (phase==Phase::Ready) {
      RECT edit{px(14),px(34),r.right-px(14),px(65)};
      fill(dc,edit,field);frame(dc,edit,accent);
    }
    if(msg==WM_PAINT) EndPaint(h,&ps);
    return 0;
  }
  case WM_DRAWITEM: {
    auto &d=*reinterpret_cast<DRAWITEMSTRUCT*>(l);
    RECT r=d.rcItem;
    if(d.CtlID==Rows) {
      bool on=(d.itemState&ODS_SELECTED)!=0;
      fill(d.hDC,r,on?workspace_ui::selection:field);
      if(d.itemID!=UINT(-1) && phase==Phase::Ready && (session || hints)) {
        auto s=item(int(d.itemData));
        if (s) {
          InflateRect(&r,-px(8),0);
          auto old=SelectObject(d.hDC,font);
          SetBkMode(d.hDC,TRANSPARENT);
          if (hints && r.right-r.left>=px(220)) {
            auto tag=vp_hint_item(session,flags(),int(d.itemData),1);
            RECT right=r;right.left=right.right-px(90);
            SetTextColor(d.hDC,secondary);
            if (tag) DrawTextW(d.hDC,tag,-1,&right,DT_SINGLELINE|DT_VCENTER|DT_RIGHT|DT_NOPREFIX);
            r.right=right.left-px(5);
          }
          SetTextColor(d.hDC,on?accent:ink);
          DrawTextW(d.hDC,s,-1,&r,DT_SINGLELINE|DT_VCENTER|DT_NOPREFIX|DT_END_ELLIPSIS);
          SelectObject(d.hDC,old);
        }
      }
    } else {
      wchar_t caption[48]{};GetWindowTextW(d.hwndItem,caption,48);
      bool primary=d.CtlID==Allow;
      fill(d.hDC,r,primary?accent:workspace_ui::selection);
      text(d.hDC,r,font,caption,primary?field:(d.CtlID==Count || d.CtlID==More)?accent:ink,DT_CENTER);
      if (GetFocus()==d.hwndItem) frame(d.hDC,r,ink);
    }
    return TRUE;
  }
  case WM_NCDESTROY:
    box=nullptr;source=nullptr;
    hints=details=expanded=granted=failed=listFits=false;
    if(session) vp_bash_close(session);
    session=nullptr;DeleteObject(font);font=nullptr;
    break;
  }
  return DefWindowProcW(h,msg,w,l);
}
static void menu(HMENU m) {
  if (hint_settings::eligible())
    keys::menuItem(m,hint_settings::Inline,L"Подсказки в строке…",keys::Suggest);
  if (!tabs.empty() && !tabs[active].viewOnly && !stopped(cur()))
    AppendMenuW(m,MF_STRING,Open,L"История Bash…");
}
static bool command(HWND h,int n) {
  const bool inlineDraft=n==hint_settings::Inline;
  if (n!=Open && !inlineDraft) return false;
  if (box) {
    const bool closing=inlineDraft==hints;
    dismiss();
    if (closing) return true;
  }
  if (inlineDraft && !hint_settings::eligible()) return true;
  if (tabs.empty() || !IsWindowEnabled(h) || editor || commands_ui::showing() ||
      output_search::current || tabs[active].viewOnly || stopped(cur()) ||
      (!tabs[active].remote() && !manual_available(cur()))) return true;
  WNDCLASSW cls{};cls.hInstance=GetModuleHandleW(nullptr);cls.lpfnWndProc=picker;
  cls.hCursor=LoadCursorW(nullptr,IDC_ARROW);cls.lpszClassName=L"VulporynBashHistory";
  if (!RegisterClassW(&cls) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return true;
  highSurrogate=0;
  suggest_ui::reset(h);
  box=CreateWindowW(cls.lpszClassName,L"История Bash",WS_CHILD|WS_CLIPSIBLINGS|WS_CLIPCHILDREN,
                    0,0,0,0,h,HMENU(INT_PTR(Root)),cls.hInstance,nullptr);
  if (!box) return true;
  source=cur();phase=Phase::Ask;
  hints=inlineDraft;
  details=expanded=granted=failed=false;
  font=monitor_ui::font();
  auto add=[&](int id,const wchar_t *type,const wchar_t *title,DWORD style){
    HWND c=CreateWindowW(type,title,WS_CHILD|style,0,0,1,1,box,HMENU(INT_PTR(id)),cls.hInstance,nullptr);
    if(c) SendMessageW(c,WM_SETFONT,WPARAM(font),FALSE);
    return c!=nullptr;
  };
  // Selectable, horizontally scrollable endpoint, never a truncated host alias.
  if (!font || !add(Host,L"EDIT",L"История Bash",ES_READONLY|ES_AUTOHSCROLL) ||
      !add(Status,L"STATIC",L"Открыть отдельное подключение SSH и прочитать ~/.bash_history? Команды останутся в памяти до закрытия. Фильтр может пропустить секреты.",SS_NOPREFIX) ||
      !add(Allow,L"BUTTON",hints?L"Разрешить один раз":L"Разрешить на сеанс",BS_OWNERDRAW) ||
      !add(Cancel,L"BUTTON",L"Не сейчас",BS_OWNERDRAW) ||
      !add(Draft,L"EDIT",L"",ES_AUTOHSCROLL|WS_CLIPSIBLINGS) ||
      !add(Rows,L"LISTBOX",L"",WS_VSCROLL|LBS_NOINTEGRALHEIGHT|LBS_NOTIFY|LBS_OWNERDRAWFIXED) ||
      !add(Count,L"BUTTON",L"",BS_OWNERDRAW) ||
      !add(More,L"BUTTON",L"Подробнее…",BS_OWNERDRAW) ||
      !add(Ghost,L"STATIC",L"",SS_NOPREFIX|SS_LEFTNOWORDWRAP) ||
      (hints && !SetWindowSubclass(control(Draft),draftProc,1,0)) ||
      !SetTimer(box,1,100,nullptr)) { dismiss();return true; }
  SendMessageW(control(Draft),EM_SETLIMITTEXT,512,0);
  if (hints) SendMessageW(control(Draft),EM_SETMARGINS,EC_LEFTMARGIN|EC_RIGHTMARGIN,0);
  SendMessageW(control(Draft),EM_SETCUEBANNER,TRUE,LPARAM(hints?L"Введите команду":L"Черновик · введите часть команды"));
  list(LB_SETITEMHEIGHT,0,px(26));
  anchor();
  session=vp_bash_prepare(source); // liveness only; allow() is the single transport entry point
  auto host=session?vp_bash_host(session):nullptr;
  if (host && *host)
    SetWindowTextW(control(Host),((hints?L"Черновик SSH   ·   ":L"История Bash   ·   ")+std::wstring(host)).c_str());
  else if (hints) SetWindowTextW(control(Host),L"Черновик SSH · Справочник");
  if (hints && !hint_settings::options.remote) ready(false);
  else if (!host || !*host) unavailable();
  else arrange();
  if (box) {
    ShowWindow(box,SW_SHOWNA);
    SetFocus(control(compact()?Draft:Cancel));
  }
  return true;
}
static bool filter(HWND h, MSG &msg) {
  // Focus can leave the draft while Return is physically held. Suppress its
  // repeats before TranslateMessage even after the panel has been destroyed.
  // A fresh press (bit 30 clear) also recovers from a lost key-up on Alt+Tab.
  static bool heldReturn = false;
  if (msg.wParam==VK_RETURN) {
    if (msg.message==WM_KEYUP || msg.message==WM_SYSKEYUP) {
      if (heldReturn) { heldReturn=false;return true; }
    } else if (msg.message==WM_KEYDOWN || msg.message==WM_SYSKEYDOWN) {
      if (heldReturn && (msg.lParam & (1L<<30))) return true;
      heldReturn=box && (msg.hwnd==h || msg.hwnd==box || IsChild(box,msg.hwnd));
      if (heldReturn) return true;
    }
  }
  if (!box) return false;
  if (msg.hwnd==h && msg.message>=WM_KEYFIRST && msg.message<=WM_KEYLAST) {
    if (msg.message!=WM_KEYDOWN || msg.wParam!=VK_ESCAPE) return true;
  } else if (msg.hwnd!=box && !IsChild(box,msg.hwnd)) return false;
  if (msg.message!=WM_KEYDOWN && msg.message!=WM_SYSKEYDOWN) return false;
  int key=int(msg.wParam), code=keys::chord(msg);
  bool repeat=(msg.lParam & (1L<<30))!=0;
  if (hints && keys::find(code)==keys::Suggest) {
    if (!repeat) openList();
    return true;
  }
  if (msg.message!=WM_KEYDOWN) return false;
  if (key==VK_ESCAPE) {
    if (compact() && expanded) {
      expanded=false;
      SetFocus(control(Draft));
      arrange();
    } else dismiss();
    return true;
  }
  if (compact() && msg.hwnd==control(Draft) && code==VK_RIGHT && !expanded &&
      atEnd() && IsWindowVisible(control(Ghost))) {
    if (!repeat) accept(true);
    return true;
  }
  if (key==VK_TAB) {
    if (phase==Phase::Ask) SetFocus(control(msg.hwnd==control(Allow)?Cancel:Allow));
    else if (phase==Phase::Ready) {
      if (hints && (msg.hwnd==control(More) || msg.hwnd==control(Cancel) ||
                    (compact() && !expanded) || GetKeyState(VK_SHIFT)<0)) {
        const int cycle[]={Draft,More,Cancel};
        int i=msg.hwnd==control(More)?1:msg.hwnd==control(Cancel)?2:0;
        SetFocus(control(cycle[(i+(GetKeyState(VK_SHIFT)<0?2:1))%3]));
      } else if (GetKeyState(VK_SHIFT)<0) SetFocus(control(Cancel));
      else if (msg.hwnd==control(Cancel)) SetFocus(control(Draft));
      else if (!repeat) accept();
    }
    return true;
  }
  if (phase==Phase::Ready && IsWindowVisible(control(Rows)) && (key==VK_DOWN || key==VK_UP)) {
    int count=int(list(LB_GETCOUNT));
    if(count>0) list(LB_SETCURSEL,std::clamp(int(list(LB_GETCURSEL))+(key==VK_DOWN?1:-1),0,count-1));
    return true;
  }
  return false;
}
} // namespace history_ui
