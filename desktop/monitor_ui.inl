// Included once by window.cpp. Session identity is the original live Tab, never
// a profile, title, tab index or terminal text. No windows/timers before opt-in.
#include <array>
#include <deque>
#include <map>
#include <memory>

extern "C" {
void *vp_monitor_open(const Tab *);
const wchar_t *vp_monitor_host(const void *);
int vp_monitor_poll(void *, double *);
void vp_monitor_config(void *, int, bool);
void vp_monitor_close(void *);
}
static void layout(HWND);
namespace monitor_ui {
constexpr UINT Toggle=50028, Switch=50029, Hold=50030, Step=50031;
constexpr UINT Panel=4400, View=4401, Pause=4402, Close=4403, Rate=4404;
constexpr UINT_PTR Timer=4405;
constexpr auto ClassName=L"VulporynMonitor";
constexpr COLORREF surface=RGB(23,31,46), edge=RGB(53,65,90), ink=RGB(224,231,242),
    soft=RGB(171,187,209), mint=RGB(92,222,178), blue=RGB(133,191,250), warn=RGB(255,202,129);
using Text=std::wstring;
using Sample=std::array<double,9>;
enum Field {Cpu, Cores, Total, Available, Disk, Used, Rx, Tx, Uptime};
struct Point { ULONGLONG time; double cpu, rx, tx; bool gap; };
static int px(float n) { return int(std::lround(scale*n)); }
static Text fixed(double v, bool decimal=false) {
  if (v<0 || !std::isfinite(v)) return L"—";
  wchar_t buf[48];
  swprintf_s(buf,decimal ? L"%.1f" : L"%.0f",v);
  Text result(buf);
  std::replace(result.begin(),result.end(),L'.',L',');
  return result;
}
static Text percent(double n) { return n<0 ? L"—" : fixed(std::round(n))+L"%"; }
static Text speed(double n) {
  if (n<0) return L"—";
  if (n<1024) return fixed(n)+L" Б/с";
  if (n<1048576) return fixed(n/1024,true)+L" КБ/с";
  return fixed(n/1048576,true)+L" МБ/с";
}
static Text sizeText(double kib) {
  if (kib<0) return L"—";
  if (kib<1048576) return fixed(kib/1024,true)+L" МБ";
  if (kib<1073741824) return fixed(kib/1048576,true)+L" ГБ";
  return fixed(kib/1073741824,true)+L" ТБ";
}
static Text uptime(double n) {
  if (n<0) return L"—";
  auto minutes=static_cast<ULONGLONG>(n/60);
  if (minutes>=1440) return std::to_wstring(minutes/1440)+L" д "+std::to_wstring(minutes/60%24)+L" ч";
  return std::to_wstring(minutes/60)+L" ч "+std::to_wstring(minutes%60)+L" мин";
}
static COLORREF level(double p, COLORREF normal=ink) { return p>=90 ? warn : normal; }
static void fill(HDC dc, int x,int y,int w,int h,COLORREF color) {
  RECT r{px(float(x)),px(float(y)),px(float(x+w)),px(float(y+h))};
  SetDCBrushColor(dc,color);
  FillRect(dc,&r,HBRUSH(GetStockObject(DC_BRUSH)));
}
static void label(HDC dc,int x,int y,int w,const Text &s,COLORREF color=ink,UINT alignment=DT_LEFT) {
  if (w<=0) return;
  RECT r{px(float(x)),px(float(y)),px(float(x+w)),px(float(y+20))};
  SetTextColor(dc,color);
  DrawTextW(dc,s.c_str(),-1,&r,alignment|DT_SINGLELINE|DT_VCENTER|DT_END_ELLIPSIS|DT_NOPREFIX);
}
struct Pane {
  HWND panel=nullptr;
  void *stream=nullptr;
  Text host;
  int interval=5, width=0, height=0, hover=-1, scroll=0;
  bool details=false, paused=false, gap=true, failed=false;
  Sample sample{};
  std::deque<Point> history;
  Pane() { sample.fill(-1); }
  ~Pane() {
    if (stream) vp_monitor_close(stream);
    if (panel) {SetWindowLongPtrW(panel,GWLP_USERDATA,0);DestroyWindow(panel);}
  }
  bool full() const { return details && !failed && height>=94; }
  double memory() const { return sample[Total]>0 && sample[Available]>=0 ? 100*(1-sample[Available]/sample[Total]) : -1; }
  double disk() const { return sample[Disk]>0 && sample[Used]>=0 ? 100*sample[Used]/sample[Disk] : -1; }
  Text summary() const {
    if (failed) return L"Мониторинг недоступен. Проверьте SSH и доступ к /proc.";
    if (history.empty()) return paused ? L"Пауза" : L"Получение данных…";
    return Text(paused ? L"Пауза · " : L"")+L"CPU "+percent(sample[Cpu])+L"    RAM "+percent(memory())+
           L"    Диск / "+percent(disk())+L"    ↓ "+speed(sample[Rx])+L"    ↑ "+speed(sample[Tx])+L"    "+uptime(sample[Uptime]);
  }
  void refresh() {
    SetWindowTextW(panel,summary().c_str());
    InvalidateRect(panel,nullptr,FALSE);
  }
  int padding() const { return width<230 ? 6 : 13; }
  int maxScroll() const { return std::max(0,496-height); }
  void arrange() {
    const bool big=full();
    if (!big) scroll=0;
    scroll=std::clamp(scroll,0,maxScroll());
    int y=big ? 6 : (width<450 && height>=54 && !failed ? height-30 : (height-26)/2);
    auto place=[&](UINT id,int x,int topY,int w,const wchar_t* name,bool show){
      HWND b=GetDlgItem(panel,id);
      if (!show) { ShowWindow(b,SW_HIDE); return; }
      SetWindowTextW(b,name);
      SetWindowPos(b,nullptr,px(float(x)),px(float(topY)),px(float(w)),px(26),SWP_NOACTIVATE|SWP_NOZORDER|SWP_SHOWWINDOW);
    };
    place(Close,width-32,y,26,L"Выключить мониторинг",true);
    place(Pause,width-61,y,26,paused?L"Продолжить":L"Пауза",!failed);
    place(View,width-147,y,83,details?L"В строку":L"Подробнее",!failed);
    Text period=std::to_wstring(interval)+L" с";
    place(Rate,width-62,height-32,54,period.c_str(),big);
    refresh();
  }
  void chart(HDC dc,int y,bool cpu) const {
    const int margin=padding(), span=width-2*margin-4;
    for (int dy:{0,25,50}) fill(dc,margin,y+dy,span+4,1,edge);
    if (history.empty()) return;
    const auto now=history.back().time;
    double cap=cpu?100.:1.;
    if (!cpu) for (auto &p:history) cap=std::max({cap,p.rx,p.tx});
    auto X=[&](const Point &p) {return margin+2+int(std::lround(span*(1.-double(now-p.time)/60000)));};
    auto trace=[&](double Point::*field,COLORREF color){
      HPEN pen=CreatePen(PS_SOLID,px(2),color);
      auto old=SelectObject(dc,pen);
      bool firstPoint=true;
      for (auto &p:history) {
        double v=p.*field;
        if (v<0) {firstPoint=true;continue;}
        int x=X(p), y1=y+50-int(std::lround(v*50/cap));
        if (!firstPoint && !p.gap) LineTo(dc,px(float(x)),px(float(y1)));
        else MoveToEx(dc,px(float(x)),px(float(y1)),nullptr);
        fill(dc,x-1,y1-1,3,3,color);
        firstPoint=false;
      }
      SelectObject(dc,old);DeleteObject(pen);
    };
    if (cpu) trace(&Point::cpu,level(sample[Cpu],mint));
    else { trace(&Point::rx,blue); trace(&Point::tx,mint); }
    Text note=cpu && sample[Cores]>=0 ? L"60 с   ·   Ядра: "+fixed(sample[Cores]) : L"Последняя минута";
    if (hover>=margin && hover<=width-margin) {
      auto nearest=std::min_element(history.begin(),history.end(),[&](auto &a,auto &b){return abs(X(a)-hover)<abs(X(b)-hover);});
      fill(dc,X(*nearest),y,1,51,soft);
      note=std::to_wstring((now-nearest->time+500)/1000)+L" с назад · "+(cpu?percent(nearest->cpu):speed(nearest->rx)+L" / "+speed(nearest->tx));
    }
    label(dc,margin,y+54,span+4,note,soft);
  }
  void paint(HDC dc) const {
    int p=padding(), w=width-2*p;
    fill(dc,0,0,width+2,height+2,surface);
    if (!full()) {
      fill(dc,0,0,width,1,edge);
      int room=width-p-(failed?35:150);
      if (!failed && width<450 && height>=54) {
        Text line=Text(paused?L"Пауза  ":L"")+L"CPU "+percent(sample[Cpu])+L"   RAM "+percent(memory())+L"   / "+percent(disk());
        int upWidth=width>=300 && !history.empty()?82:0;
        label(dc,p,5,w-upWidth,history.empty()?summary():line,paused?warn:level(std::max({sample[Cpu],memory(),disk()})));
        if (upWidth) label(dc,width-p-upWidth,5,upWidth,uptime(sample[Uptime]),soft,DT_RIGHT);
        if (!history.empty()) label(dc,p,height-27,room,L"↓ "+speed(sample[Rx])+L"  ↑ "+speed(sample[Tx]),soft);
      } else if (failed || history.empty()) {
        label(dc,p,(height-20)/2,room,summary(),failed||paused?warn:ink);
      } else if (room>=575) {
        int y=(height-20)/2;
        if (paused) label(dc,p,y,47,L"Пауза",warn);
        else {
          auto pen=CreatePen(PS_SOLID,px(1.6f),mint);auto old=SelectObject(dc,pen);
          int x=px(float(p)),mid=px(float(y+10));
          POINT pulse[]={{x,mid},{x+px(4),mid},{x+px(7),mid-px(6)},
                         {x+px(11),mid+px(6)},{x+px(14),mid},{x+px(18),mid}};
          Polyline(dc,pulse,6);SelectObject(dc,old);DeleteObject(pen);
        }
        int x=p+(paused?48:30);
        label(dc,x,y,76,L"CPU  "+percent(sample[Cpu]),level(sample[Cpu]));
        label(dc,x+78,y,76,L"RAM  "+percent(memory()),level(memory()));
        label(dc,x+156,y,86,L"Диск /  "+percent(disk()),level(disk()));
        label(dc,x+246,y,96,L"↓ "+speed(sample[Rx]),blue);
        label(dc,x+345,y,96,L"↑ "+speed(sample[Tx]),mint);
        label(dc,x+444,y,width-x-594,uptime(sample[Uptime]),soft);
      } else {
        Text left=Text(paused?L"Пауза · ":L"")+L"CPU "+percent(sample[Cpu])+L"   RAM "+percent(memory())+L"   / "+percent(disk());
        label(dc,p,height>=54?5:(height-20)/2,room,left,paused?warn:level(std::max({sample[Cpu],memory(),disk()})));
        if (height>=54) label(dc,p,30,room,L"↓ "+speed(sample[Rx])+L"  ↑ "+speed(sample[Tx])+L"  "+uptime(sample[Uptime]),soft);
      }
      return;
    }
    fill(dc,0,0,1,height,edge);
    label(dc,p,9,width-151-p,host,ink);
    fill(dc,0,37,width,1,edge);
    int saved=SaveDC(dc);
    IntersectClipRect(dc,0,px(38),px(float(width)),px(float(height-38)));
    int y=46-scroll;
    label(dc,p,y,w-56,L"Процессор");
    label(dc,p,y,w,percent(sample[Cpu]),level(sample[Cpu],mint),DT_RIGHT);
    chart(dc,y+26,true);
    auto meter=[&](int topY,const wchar_t* name,double total,double used,double ratio,COLORREF color){
      fill(dc,p,topY-6,w,1,edge);
      label(dc,p,topY,60,name);
      label(dc,p+60,topY,w-60,sizeText(used)+L" / "+sizeText(total),level(ratio),DT_RIGHT);
      fill(dc,p,topY+25,w,5,edge);
      if (ratio>=0) fill(dc,p,topY+25,int(w*ratio/100),5,level(ratio,color));
      label(dc,p,topY+32,w-42,L"Свободно: "+sizeText(ratio<0?-1:total-used),soft);
      label(dc,p,topY+32,w,percent(ratio),level(ratio,soft),DT_RIGHT);
    };
    meter(y+116,L"Память",sample[Total],memory()<0?-1:sample[Total]-sample[Available],memory(),blue);
    meter(y+183,L"Диск /",sample[Disk],sample[Used],disk(),mint);
    fill(dc,p,y+244,w,1,edge);
    label(dc,p,y+250,w,L"Сеть");
    label(dc,p,y+272,w/2,L"↓ "+speed(sample[Rx]),blue);
    label(dc,p+w/2,y+272,w/2,L"↑ "+speed(sample[Tx]),mint,DT_RIGHT);
    chart(dc,y+300,false);
    fill(dc,p,y+380,w,1,edge);
    label(dc,p,y+386,w-80,L"Время работы",soft);
    label(dc,p,y+386,w,uptime(sample[Uptime]),ink,DT_RIGHT);
    RestoreDC(dc,saved);
    if (maxScroll()) {
      int length=height-76, thumb=std::max(6,length*length/420);
      fill(dc,width-4,38+(length-thumb)*scroll/maxScroll(),3,thumb,soft);
    }
    fill(dc,0,height-38,width,1,edge);
    label(dc,p,height-29,width-66-p,paused?L"Пауза":history.empty()?L"Получение данных…":L"Интервал обновления",paused?warn:soft);
  }
};
static std::map<const Tab*,std::unique_ptr<Pane>> panes;
static Pane *get(const Tab *tab) {
  auto it=panes.find(tab);
  return it==panes.end()?nullptr:it->second.get();
}
// Calculate the reserved and terminal rectangles together, before SFTP layout.
static Area split(Area &a,const Pane &m) {
  Area panel=a;
  if (m.details && !m.failed && a.w>=650 && a.h>=130) {
    panel.w=278; a.w-=panel.w; panel.x+=a.w;
  } else {
    float want=(m.details&&!m.failed)?std::min(496.f,a.h*.56f):a.w<750&&!m.failed?60.f:37.f;
    panel.h=std::min(want,std::max(0.f,a.h-60));
    if (panel.h<28) panel.h=0;
    a.h-=panel.h; panel.y+=a.h;
  }
  return panel;
}
static void reserve(const Tab *tab,Area &a) {
  if (auto m=get(tab)) split(a,*m);
}
static void sync(HWND h) {
  for (auto it=panes.begin();it!=panes.end();) {
    const Tab *tab=it->first;
    auto &m=*it->second;
    if (tabInputLocked(tab)) { it=panes.erase(it);continue; }
    ++it;
    auto &page=tabs[active];
    if (tab!=page.p && tab!=page.other) {ShowWindow(m.panel,SW_HIDE);continue;}
    auto a=baseArea(page,tab==page.other);
    auto b=split(a,m);
    if (b.h<=0 || b.w<150) {ShowWindow(m.panel,SW_HIDE);continue;}
    m.width=int(b.w);m.height=int(b.h);
    SetWindowPos(m.panel,HWND_TOP,px(b.x),px(b.y),px(b.w),px(b.h),SWP_NOACTIVATE|SWP_SHOWWINDOW);
    m.arrange();
  }
  if (panes.empty()) KillTimer(h,Timer);
}
static void tick(HWND h) {
  bool resize=false,live=false;
  for (auto it=panes.begin();it!=panes.end();) {
    auto &m=*it->second;
    bool gone=tabInputLocked(it->first) || stopped(const_cast<Tab*>(it->first));
    Sample next{};
    int result=gone?-1:m.stream?vp_monitor_poll(m.stream,next.data()):0;
    if (result==-1) {it=panes.erase(it);resize=true;continue;}
    ++it;
    if (result<0) {
      vp_monitor_close(m.stream);m.stream=nullptr;
      m.failed=true;m.history.clear();m.details=false;resize=true;continue;
    }
    live|=m.stream!=nullptr;
    if (result==1 && !m.paused) {
      auto now=GetTickCount64();
      while (!m.history.empty() && (now-m.history.front().time>60000 || m.history.size()>=64)) m.history.pop_front();
      m.sample=next;
      m.history.push_back({now,next[Cpu],next[Rx],next[Tx],m.gap});
      m.gap=false;
      m.refresh();
    }
  }
  if (!live) KillTimer(h,Timer);
  if (resize) layout(h);
}
static void change(HWND h,Tab *tab,UINT id) {
  auto m=get(tab);
  if (!m || tabInputLocked(tab)) return;
  if (id==Close) {panes.erase(tab);layout(h);return;}
  if (!m->stream || stopped(tab)) return;
  if (id==View) {
    m->details=!m->details;m->scroll=0;m->hover=-1;
    layout(h);return;
  }
  if (id==Pause) {m->paused=!m->paused;m->gap=true;}
  else if (id==Rate) m->interval=m->interval==5?10:m->interval==10?2:5;
  else return;
  vp_monitor_config(m->stream,m->interval,m->paused);
  m->arrange();
}
static bool scrollBy(Pane &m,int delta) {
  if (!m.full()) return false;
  m.scroll=std::clamp(m.scroll-delta*56/WHEEL_DELTA,0,m.maxScroll());
  m.hover=-1;InvalidateRect(m.panel,nullptr,FALSE);return true;
}
static bool wheelAt(POINT screen,int delta) {
  for (auto &entry:panes) {
    auto &m=*entry.second;
    RECT r{};
    if (IsWindowVisible(m.panel) && GetWindowRect(m.panel,&r) && PtInRect(&r,screen)) {
      scrollBy(m,delta);return true;
    }
  }
  return false;
}
static HFONT font() {
  return CreateFontW(-px(13),0,0,0,FW_NORMAL,FALSE,FALSE,FALSE,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");
}
static LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM wp,LPARAM lp) {
  auto tab=reinterpret_cast<Tab*>(GetWindowLongPtrW(h,GWLP_USERDATA));
  auto m=tab ? get(tab) : nullptr;
  if (!m || m->panel!=h) return DefWindowProcW(h,msg,wp,lp);
  switch(msg) {
  case WM_ERASEBKGND:return 1;
  case WM_PAINT:case WM_PRINTCLIENT: {
    PAINTSTRUCT ps{};
    HDC out=msg==WM_PAINT?BeginPaint(h,&ps):HDC(wp);
    RECT r{};GetClientRect(h,&r);
    auto dc=CreateCompatibleDC(out);auto bitmap=CreateCompatibleBitmap(out,r.right,r.bottom);
    auto prev=SelectObject(dc,bitmap);auto f=font();auto old=SelectObject(dc,f);
    SetBkMode(dc,TRANSPARENT);m->paint(dc);
    BitBlt(out,0,0,r.right,r.bottom,dc,0,0,SRCCOPY);
    SelectObject(dc,old);DeleteObject(f);SelectObject(dc,prev);DeleteObject(bitmap);DeleteDC(dc);
    if (msg==WM_PAINT) EndPaint(h,&ps);
    return 0;
  }
  case WM_DRAWITEM: {
    auto &d=*reinterpret_cast<DRAWITEMSTRUCT*>(lp);
    auto dc=d.hDC;int saved=SaveDC(dc);auto f=font();SelectObject(dc,f);
    SetDCBrushColor(dc,(d.itemState&ODS_SELECTED)?RGB(45,69,82):surface);
    FillRect(dc,&d.rcItem,HBRUSH(GetStockObject(DC_BRUSH)));
    SetBkMode(dc,TRANSPARENT);SetTextColor(dc,d.CtlID==View?mint:ink);
    int x=d.rcItem.right/2,y=d.rcItem.bottom/2;
    if (d.CtlID==Close || d.CtlID==Pause) {
      auto pen=CreatePen(PS_SOLID,px(1.6f),d.CtlID==Pause&&m->paused?warn:soft);
      SelectObject(dc,pen);int k=px(5);
      if (d.CtlID==Close) {
        MoveToEx(dc,x-k,y-k,nullptr);LineTo(dc,x+k,y+k);
        MoveToEx(dc,x+k,y-k,nullptr);LineTo(dc,x-k,y+k);
      } else if (m->paused) {
        MoveToEx(dc,x-k+1,y-k,nullptr);LineTo(dc,x+k,y);LineTo(dc,x-k+1,y+k);LineTo(dc,x-k+1,y-k);
      } else for (int dx:{-px(3),px(3)}) {MoveToEx(dc,x+dx,y-k,nullptr);LineTo(dc,x+dx,y+k);}
      RestoreDC(dc,saved);DeleteObject(pen);
    } else {
      wchar_t s[32]{};GetWindowTextW(d.hwndItem,s,32);
      if (d.CtlID==Rate) { SetDCBrushColor(dc,edge);FrameRect(dc,&d.rcItem,HBRUSH(GetStockObject(DC_BRUSH))); }
      DrawTextW(dc,s,-1,&d.rcItem,DT_CENTER|DT_VCENTER|DT_SINGLELINE|DT_NOPREFIX);
      RestoreDC(dc,saved);
    }
    DeleteObject(f);return TRUE;
  }
  case WM_MOUSEMOVE: {
    if (!m->full()) break;
    TRACKMOUSEEVENT tracking{sizeof(tracking),TME_LEAVE,h,0};TrackMouseEvent(&tracking);
    int y=int(GET_Y_LPARAM(lp)/scale)+m->scroll;
    m->hover=((y>=72&&y<=122)||(y>=346&&y<=396))?int(GET_X_LPARAM(lp)/scale):-1;
    InvalidateRect(h,nullptr,FALSE);return 0;
  }
  case WM_MOUSELEAVE:m->hover=-1;InvalidateRect(h,nullptr,FALSE);return 0;
  case WM_MOUSEWHEEL:scrollBy(*m,GET_WHEEL_DELTA_WPARAM(wp));return 0;
  case WM_COMMAND:
    if (lp && HIWORD(wp)==BN_CLICKED && HWND(lp)==GetDlgItem(h,LOWORD(wp)) && IsWindowVisible(h)) {
      auto owner=GetParent(h);
      SetFocus(owner);change(owner,tab,LOWORD(wp));return 0;
    }
    break;
  }
  return DefWindowProcW(h,msg,wp,lp);
}
static void toggle(HWND h) {
  if (tabs.empty() || !IsWindowEnabled(h) || tabs[active].viewOnly) return;
  auto tab=cur();
  if (get(tab)) return change(h,tab,Close);
  if (stopped(tab) || (!tabs[active].remote() && !manual_available(tab))) return;
  WNDCLASSW cls{};cls.hInstance=GetModuleHandle(nullptr);cls.lpfnWndProc=proc;
  cls.hCursor=LoadCursor(nullptr,IDC_ARROW);cls.lpszClassName=ClassName;
  if (!RegisterClassW(&cls) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return;
  auto m=std::make_unique<Pane>();
  m->panel=CreateWindowW(ClassName,L"",WS_CHILD|WS_CLIPCHILDREN|WS_CLIPSIBLINGS,0,0,0,0,h,
                         HMENU(INT_PTR(Panel)),cls.hInstance,nullptr);
  if (!m->panel) return;
  SetWindowLongPtrW(m->panel,GWLP_USERDATA,LONG_PTR(tab));
  for (auto id:{View,Pause,Close,Rate})
    if (!CreateWindowW(L"BUTTON",L"",WS_CHILD|BS_OWNERDRAW,0,0,0,0,m->panel,
                       HMENU(INT_PTR(id)),cls.hInstance,nullptr)) return;
  if (!SetTimer(h,Timer,200,nullptr)) return;
  m->stream=vp_monitor_open(tab);
  if (m->stream) {
    auto host=vp_monitor_host(m->stream);
    m->host=host?host:L"SSH";
  }
  else m->failed=true;
  panes.emplace(tab,std::move(m));
  layout(h);
}
static void menu(HMENU menu) {
  if (tabs.empty() || tabs[active].viewOnly || stopped(cur())) return;
  auto m=get(cur());
  AppendMenuW(menu,MF_STRING,Toggle,m?L"Выключить мониторинг":L"Включить мониторинг SSH");
  if (!m || !m->stream) return;
  AppendMenuW(menu,MF_STRING,Switch,m->details?L"Мониторинг: в строку":L"Мониторинг: подробнее");
  AppendMenuW(menu,MF_STRING,Hold,m->paused?L"Продолжить мониторинг":L"Приостановить мониторинг");
  if (m->details) AppendMenuW(menu,MF_STRING,Step,(L"Интервал: "+std::to_wstring(m->interval)+L" с · сменить").c_str());
}
static bool command(HWND h,int n) {
  if (n<int(Toggle) || n>int(Step) || tabs.empty()) return false;
  if (n==Toggle) toggle(h);
  else change(h,cur(),n==Switch?View:n==Hold?Pause:Rate);
  return true;
}
} // namespace monitor_ui
