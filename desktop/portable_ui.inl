// Included by window.cpp before any of the terminal panels. Only the child attaches;
// the source window never switches its settings or passes a path or password.
#pragma once
#include <shobjidl.h>
#include "portable.h"

namespace portable_ui {
using std::wstring;
// Jade, matching workspaces_ui.inl without requiring a terminal at startup.
constexpr COLORREF panel=RGB(25,34,53),field=RGB(16,20,33),edge=RGB(55,70,93),
  ink=RGB(220,227,242),secondary=RGB(168,184,206),accent=RGB(92,222,178),danger=RGB(255,154,165);
static void fill(HDC dc,RECT r,COLORREF color){
  SetDCBrushColor(dc,color);FillRect(dc,&r,HBRUSH(GetStockObject(DC_BRUSH)));
}
static void frame(HDC dc,RECT r,COLORREF color){
  SetDCBrushColor(dc,color);FrameRect(dc,&r,HBRUSH(GetStockObject(DC_BRUSH)));
}
static void text(HDC dc,RECT r,HFONT font,LPCWSTR s,COLORREF color,UINT align=DT_LEFT){
  auto old=SelectObject(dc,font);
  SetTextColor(dc,color);SetBkMode(dc,TRANSPARENT);
  DrawTextW(dc,s,-1,&r,DT_SINGLELINE|DT_VCENTER|DT_NOPREFIX|DT_END_ELLIPSIS|align);
  SelectObject(dc,old);
}
constexpr wchar_t cls[]=L"VulporynPortable";
enum Id {
  Path=4901,Browse,Expand,Profiles,Metadata,Appearance,Keys,Encrypt,Password,Repeat,
  Existing,Submit,Close,Summary,Warning,Status,Where,PasswordLabel,RepeatLabel,Safe,Note
};

// Read directly into the final buffer, including for short (inline) strings.
// Never accept a truncated edit, normalize spaces or turn an error into plain mode.
struct Secret {
  wstring value;
  Secret()=default;
  Secret(const Secret&)=delete;
  Secret& operator=(const Secret&)=delete;
  ~Secret(){if(!value.empty())SecureZeroMemory(value.data(),value.size()*sizeof(wchar_t));}
  bool read(HWND edit){
    int n=GetWindowTextLengthW(edit);
    if(n<=0 || n>1024)return false;
    value.resize(n);
    return GetWindowTextW(edit,value.data(),n+1)==n;
  }
};

static HRESULT choose(HWND h,bool opening,wstring& path){
  Microsoft::WRL::ComPtr<IFileOpenDialog> picker;
  HRESULT hr=CoCreateInstance(CLSID_FileOpenDialog,nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&picker));
  FILEOPENDIALOGOPTIONS flags{};
  if(SUCCEEDED(hr))hr=picker->GetOptions(&flags);
  if(SUCCEEDED(hr))hr=picker->SetOptions(flags|FOS_PICKFOLDERS|FOS_FORCEFILESYSTEM|FOS_NOCHANGEDIR|FOS_DONTADDTORECENT);
  if(SUCCEEDED(hr))hr=picker->SetTitle(opening?L"Папка с vulporyn.vp1":L"Выберите пустую папку для копии");
  if(SUCCEEDED(hr))hr=picker->Show(h);
  Microsoft::WRL::ComPtr<IShellItem> item;
  if(SUCCEEDED(hr))hr=picker->GetResult(&item);
  PWSTR name=nullptr;
  if(SUCCEEDED(hr))hr=item->GetDisplayName(SIGDN_FILESYSPATH,&name);
  if(SUCCEEDED(hr))path=name;
  CoTaskMemFree(name);
  return hr;
}

struct Picker {
  HWND h{},owner{},hover{};
  bool opening=false,expanded=false,busy=false,done=false,success=false,arranging=false;
  bool includeMetadata=true;
  int dpi=96,footer=0;
  HFONT normal{},title{},fixed{},icons{};
  RECT boxes[3]{};
  wstring error;
  ~Picker(){for(auto f:{normal,title,fixed,icons})if(f)DeleteObject(f);}
  HWND get(int id)const{return GetDlgItem(h,id);}
  int px(int n)const{return MulDiv(n,dpi,96);}
  bool checked(int id)const{return SendMessageW(get(id),BM_GETCHECK,0,0)==BST_CHECKED;}
  unsigned mask()const{
    return (checked(Profiles)?1u|(checked(Metadata)?2u:0u):0u) |
           (checked(Appearance)?4u:0u) | (checked(Keys)?8u:0u);
  }
  void clear(){
    for(int id:{Password,Repeat})if(HWND edit=get(id)){
      // Replace the edit's contents before emptying it, including on Cancel.
      int n=GetWindowTextLengthW(edit);
      if(n>0 && n<=1025){
        wchar_t blank[1026]{};
        std::fill_n(blank,n,L' ');
        SetWindowTextW(edit,blank);
      }
      SetWindowTextW(edit,L"");
      SendMessageW(edit,EM_EMPTYUNDOBUFFER,0,0);
    }
  }
  void fonts(int next){
    if(normal && next==dpi)return;
    dpi=next;
    HFONT old[]={normal,title,fixed,icons};
    auto font=[&](int size,LPCWSTR face=L"Segoe UI",int weight=FW_NORMAL){
      return CreateFontW(-px(size),0,0,0,weight,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,face);
    };
    normal=font(13);title=font(15,L"Segoe UI",FW_SEMIBOLD);
    fixed=font(14,L"Consolas");icons=font(14,L"Segoe MDL2 Assets");
    for(HWND c=GetWindow(h,GW_CHILD);c;c=GetWindow(c,GW_HWNDNEXT))
      SendMessageW(c,WM_SETFONT,WPARAM(GetDlgCtrlID(c)==Path?fixed:normal),FALSE);
    for(auto f:old)if(f)DeleteObject(f);
  }
  static LRESULT CALLBACK child(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
  bool controls(){
    auto make=[&](int id,LPCWSTR type,LPCWSTR label,DWORD style){
      HWND c=CreateWindowExW(0,type,label,WS_CHILD|style,0,0,1,1,h,HMENU(INT_PTR(id)),GetModuleHandleW(nullptr),nullptr);
      if(!c)return false;
      if(style&WS_TABSTOP)return SetWindowSubclass(c,child,id,DWORD_PTR(this))!=FALSE;
      return true;
    };
    auto button=[&](int id,LPCWSTR label){return make(id,L"BUTTON",label,WS_TABSTOP|BS_OWNERDRAW);};
    auto check=[&](int id,LPCWSTR label){return make(id,L"BUTTON",label,WS_TABSTOP|BS_AUTOCHECKBOX);};
    auto label=[&](int id,LPCWSTR s){return make(id,L"STATIC",s,SS_LEFT|SS_NOPREFIX);};
    auto edit=[&](int id){
      if(!make(id,L"EDIT",L"",WS_TABSTOP|ES_AUTOHSCROLL|(id==Path?0:ES_PASSWORD)))return false;
      // Permit one extra unit so oversized input is rejected rather than silently shortened.
      SendMessageW(get(id),EM_SETLIMITTEXT,id==Path?32768:1025,0);
      return true;
    };
    if(!label(Where,opening?L"Папка с файлом vulporyn.vp1":L"Новая или пустая папка для копии данных этого ПК") ||
       !edit(Path) || !button(Browse,L"Обзор…") || !label(Summary,L"") || !button(Expand,L"Выбрать данные") ||
       !check(Profiles,L"Профили SSH") || !check(Metadata,L"Группы, теги и избранное") ||
       !check(Appearance,L"Оформление") || !check(Keys,L"Горячие клавиши") ||
       !check(Encrypt,L"Зашифровать мастер-паролем") ||
       !label(PasswordLabel,opening?L"Мастер-пароль (только для зашифрованной копии)":L"Мастер-пароль") ||
       !edit(Password) || !label(RepeatLabel,L"Повторите пароль") || !edit(Repeat) ||
       !label(Safe,opening?L"Изменения сохраняются в выбранной папке.":L"Пароли серверов, ключи и история не копируются.") ||
       !label(Warning,L"Без шифрования адреса и логины видны всем.") ||
       !label(Note,opening?L"Открывайте копии только с доверенных носителей.":L"Исходные настройки останутся на этом ПК.") ||
       !label(Status,L"") || !button(Existing,opening?L"Отмена":L"Открыть готовую…") ||
       !button(Submit,opening?L"Открыть в новом окне":L"Создать копию") || !button(Close,L"Закрыть"))return false;
    for(int id=Profiles;id<=Keys;++id)SendMessageW(get(id),BM_SETCHECK,BST_CHECKED,0);
    return true;
  }
  void arrange(){
    if(!h || arranging)return;
    arranging=true;
    MONITORINFO mi{sizeof(mi)};
    if(!GetMonitorInfoW(MonitorFromWindow(h,MONITOR_DEFAULTTONEAREST),&mi))
      mi.rcWork={0,0,GetSystemMetrics(SM_CXSCREEN),GetSystemMetrics(SM_CYSCREEN)};
    RECT work=mi.rcWork;
    int ww=work.right-work.left,wh=work.bottom-work.top;
    // Reserve room for the largest state, including a wrapped validation error.
    fonts(std::max(1,std::min({int(GetDpiForWindow(h)),MulDiv(ww-8,96,484),MulDiv(wh-8,96,590)})));
    bool creating=!opening && !done, detail=creating && expanded, protect=creating && checked(Encrypt);
    int width=detail?484:416,inner=width-32;
    auto place=[&](int id,bool show,int x,int y,int w,int ht){
      if(!show){ShowWindow(get(id),SW_HIDE);return;}
      SetWindowPos(get(id),nullptr,px(x),px(y),px(x+w)-px(x),px(y+ht)-px(y),SWP_NOACTIVATE|SWP_NOZORDER|SWP_SHOWWINDOW);
    };
    auto box=[&](int i,int id,bool show,int x,int y,int w){
      boxes[i]=show?RECT{px(x),px(y),px(x+w),px(y+32)}:RECT{};
      place(id,show,x+7,y+6,w-14,20);
    };
    auto row=[&](int id,bool show,int& y,int gap=5){
      if(!show){ShowWindow(get(id),SW_HIDE);return;}
      wchar_t s[1024]{};GetWindowTextW(get(id),s,1024);
      HDC dc=GetDC(h);auto old=SelectObject(dc,normal);RECT r{0,0,px(inner)-1,0};
      DrawTextW(dc,s,-1,&r,DT_CALCRECT|DT_WORDBREAK|DT_NOPREFIX);
      SelectObject(dc,old);ReleaseDC(h,dc);
      int height=std::max(19,MulDiv(r.bottom,96,dpi)+2);
      place(id,true,16,y,inner,height);y+=height+gap;
    };
    place(Close,true,width-43,6,36,32);
    int y=44;
    row(Where,true,y);
    box(0,Path,true,16,y,done?inner:inner-101);
    place(Browse,!done,width-109,y,93,32);y+=42;
    unsigned bits=mask();
    if(creating){
      EnableWindow(get(Metadata),checked(Profiles));
      wstring list;
      auto append=[&](unsigned bit,LPCWSTR name){if(bits&bit){if(!list.empty())list+=L", ";list+=name;}};
      append(1,L"Профили SSH");append(2,L"группы и метки");append(4,L"оформление");append(8,L"горячие клавиши");
      if(!list.empty())CharUpperBuffW(list.data(),1);
      SetWindowTextW(get(Summary),bits?list.c_str():L"Ничего не выбрано");
      SetWindowTextW(get(Expand),detail?L"Свернуть список":L"Выбрать данные");
    }
    row(Summary,creating && !detail,y,0);
    place(Expand,creating,16,y,163,27);if(creating)y+=30;
    for(int id=Profiles;id<=Keys;++id){
      place(id,detail,16,y,inner,29);if(detail)y+=29;
    }
    if(detail)y+=7;
    place(Encrypt,creating,16,y,inner,28);if(creating)y+=31;
    int half=(inner-12)/2;
    place(PasswordLabel,protect || opening,16,y,opening?inner:half,20);
    place(RepeatLabel,protect,28+half,y,half,20);
    box(1,Password,protect || opening,16,y+22,opening?inner:half);
    box(2,Repeat,protect,28+half,y+22,half);
    if(protect || opening)y+=64;
    row(Safe,!done,y);
    row(Warning,creating && (bits&1) && !protect,y);
    SetWindowTextW(get(Note),opening?L"Открывайте копии только с доверенных носителей.":
      protect?L"Пароль не сохраняется. От 8 до 1024 байт в UTF-8.":L"Исходные настройки останутся на этом ПК.");
    row(Note,!done,y);
    SetWindowTextW(get(Status),done?L"Копия создана. На этом ПК настройки не изменились.":error.c_str());
    row(Status,done || !error.empty(),y);
    footer=y+6;
    place(Existing,true,15,footer+10,151,33);
    int primary=opening?178:123;
    place(Submit,true,width-primary-15,footer+10,primary,33);
    EnableWindow(get(Submit),opening || done || bits!=0);
    int w=px(width),ht=px(footer+54);
    RECT anchor{};GetWindowRect(h,&anchor);
    int x=anchor.right-w,y0=anchor.top;
    if(!IsWindowVisible(h)){
      if(owner){GetWindowRect(owner,&anchor);x=anchor.right-px(10)-w;y0=anchor.top+px(38);}
      else{x=work.left+(ww-w)/2;y0=work.top+(wh-ht)/2;}
    }
    x=std::clamp(x,int(work.left),int(std::max(work.left,work.right-w)));
    y0=std::clamp(y0,int(work.top),int(std::max(work.top,work.bottom-ht)));
    SetWindowPos(h,nullptr,x,y0,w,ht,SWP_NOACTIVATE|SWP_NOZORDER);
    RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN);
    arranging=false;
  }
  void paint(HDC dc){
    RECT r{};GetClientRect(h,&r);fill(dc,r,panel);
    RECT foot=r;foot.top=px(footer);fill(dc,foot,RGB(22,29,44));
    fill(dc,{0,foot.top,r.right,foot.top+1},edge);frame(dc,r,edge);
    text(dc,{px(16),px(6),px(36),px(38)},icons,L"\xEDA2",accent);
    text(dc,{px(42),px(6),r.right-px(45),px(38)},title,L"Переносная папка",ink);
    for(int i=0;i<3;++i)if(!IsRectEmpty(&boxes[i])){
      fill(dc,boxes[i],field);
      frame(dc,boxes[i],GetFocus()==get(i==0?Path:i==1?Password:Repeat)?accent:edge);
    }
    if(expanded && !done){
      RECT a{},b{};GetWindowRect(get(Profiles),&a);GetWindowRect(get(Keys),&b);
      MapWindowPoints(nullptr,h,reinterpret_cast<POINT*>(&a),2);
      MapWindowPoints(nullptr,h,reinterpret_cast<POINT*>(&b),2);
      for(auto y:{a.top-1,b.bottom+1})fill(dc,{a.left,y,a.right,y+1},edge);
    }
  }
  void button(HWND c,HDC dc,bool pressed){
    int id=GetDlgCtrlID(c);RECT r{};GetClientRect(c,&r);
    bool enabled=IsWindowEnabled(c),hot=hover==c && enabled,primary=id==Submit && enabled;
    COLORREF back=primary?(pressed?RGB(69,192,153):hot?RGB(122,238,202):accent):
      hot?RGB(36,54,74):id==Existing || id==Submit?RGB(22,29,44):panel;
    COLORREF fg=!enabled?secondary:primary?field:id==Existing || id==Expand?RGB(139,206,255):ink;
    fill(dc,r,back);
    if(id==Browse || (id==Submit && !enabled))frame(dc,r,edge);
    if(GetFocus()==c){RECT f=r;InflateRect(&f,-2,-2);frame(dc,f,primary?field:accent);}
    wchar_t s[64]{};GetWindowTextW(c,s,64);
    RECT label=r;label.left+=px(4);
    if(id>=Profiles && id<=Encrypt){
      int t=(r.bottom-px(15))/2;
      RECT check{px(4),t,px(19),t+px(15)};
      if(enabled && checked(id)){
        fill(dc,check,accent);text(dc,check,icons,L"\xE73E",field,DT_CENTER);
      }else frame(dc,check,enabled?secondary:edge);
      label.left=px(28);text(dc,label,normal,s,fg);
    }else if(id==Close)text(dc,r,icons,L"\xE711",fg,DT_CENTER);
    else if(id==Browse){
      text(dc,{px(9),0,px(28),r.bottom},icons,L"\xE8B7",fg,DT_CENTER);
      label.left=px(33);text(dc,label,normal,s,fg);
    }else if(id==Expand){
      text(dc,label,normal,s,fg);label.left=px(122);
      text(dc,label,icons,expanded?L"\xE70E":L"\xE70D",fg);
    }else text(dc,id==Existing?label:r,normal,s,fg,id==Existing?DT_LEFT:DT_CENTER);
  }
  bool submit(){
    int n=GetWindowTextLengthW(get(Path));
    if(n<=0 || n>32767){error=L"Укажите полный путь к папке.";return false;}
    wstring dir(n,L'\0');
    if(GetWindowTextW(get(Path),dir.data(),n+1)!=n){error=L"Не удалось прочитать путь. Введите его ещё раз.";return false;}
    Secret pass,confirmation;
    if(opening?GetWindowTextLengthW(get(Password))!=0:checked(Encrypt)){
      if(!pass.read(get(Password))){error=L"Введите мастер-пароль длиной от 8 до 1024 байт.";return false;}
      int bytes=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,pass.value.data(),int(pass.value.size()),nullptr,0,nullptr,nullptr);
      if(bytes<8 || bytes>1024){error=L"Длина мастер-пароля должна быть от 8 до 1024 байт в UTF-8.";return false;}
      if(!opening && (!confirmation.read(get(Repeat)) || confirmation.value!=pass.value)){
        error=L"Пароли не совпадают. Введите их ещё раз.";return false;
      }
    }
    if(opening)return portable::attach(dir,pass.value,error);
    std::string data;
    unsigned bits=mask();
    return bits && portable_export(bits,data,error) && portable::create(dir,data,pass.value,error);
  }
  void action(int id){
    if(busy || !h || !IsWindowVisible(get(id)) || !IsWindowEnabled(get(id)))return;
    busy=true;error.clear();
    if(id==Close || (id==Existing && opening) || (id==Submit && done)){DestroyWindow(h);return;}
    if(id==Existing){
      clear();
      if(portable::spawn(owner)){success=true;DestroyWindow(h);return;}
      error=L"Не удалось запустить новое окно. Повторите попытку.";
    }else if(id==Browse){
      // Both callers initialize OLE. Manual entry remains available if the shell fails.
      wstring dir;HRESULT hr=choose(h,opening,dir);
      if(!h)return;
      if(SUCCEEDED(hr))SetWindowTextW(get(Path),dir.c_str());
      else if(hr!=HRESULT_FROM_WIN32(ERROR_CANCELLED))error=L"Не удалось открыть список папок. Введите путь вручную.";
    }else if(id==Profiles){
      SendMessageW(get(Metadata),BM_SETCHECK,checked(Profiles) && includeMetadata?BST_CHECKED:BST_UNCHECKED,0);
    }else if(id==Metadata)includeMetadata=checked(Metadata);
    else if(id==Expand)expanded=!expanded;
    else if(id==Encrypt && !checked(Encrypt))clear();
    else if(id==Submit){
      HCURSOR old=SetCursor(LoadCursorW(nullptr,IDC_WAIT));
      bool ok=submit();SetCursor(old);
      if(!h)return;
      clear();
      if(ok){
        success=true;
        if(opening){DestroyWindow(h);return;}
        done=true;
        SetWindowTextW(get(Where),L"Папка с копией");
        SendMessageW(get(Path),EM_SETREADONLY,TRUE,0);
        SetWindowTextW(get(Submit),L"Закрыть");
      }else if(error.empty())error=opening?L"Не удалось открыть копию. Проверьте папку и пароль.":L"Не удалось создать копию. Проверьте папку и права записи.";
    }
    arrange();busy=false;
    if(id==Encrypt && checked(Encrypt))SetFocus(get(Password));
    if(id==Submit){
      bool needPass=GetWindowTextLengthW(get(Path)) && (opening || checked(Encrypt));
      SetFocus(get(done?Submit:needPass?Password:Path));
    }
  }
};

inline LRESULT CALLBACK Picker::child(HWND c,UINT m,WPARAM w,LPARAM l,UINT_PTR id,DWORD_PTR data){
  auto p=reinterpret_cast<Picker*>(data);
  if(id==Password || id==Repeat){
    if(m==WM_COPY || m==WM_CUT || m==WM_PASTE || m==WM_CONTEXTMENU || m==WM_UNDO || m==EM_UNDO)return 0;
    if(m==WM_CHAR && (w==3 || w==22 || w==24 || w==26))return 0;
    if(m==WM_KEYDOWN && ((GetKeyState(VK_CONTROL)<0 && (w=='V' || w=='C' || w=='X' || w==VK_INSERT)) ||
                         (GetKeyState(VK_SHIFT)<0 && (w==VK_INSERT || w==VK_DELETE))))return 0;
  }
  if(id>=Profiles && id<=Encrypt){
    if(m==WM_PAINT){PAINTSTRUCT ps{};HDC dc=BeginPaint(c,&ps);p->button(c,dc,false);EndPaint(c,&ps);return 0;}
    if(m==WM_PRINTCLIENT){p->button(c,HDC(w),false);return 0;}
  }
  if(m==WM_MOUSEMOVE && p->hover!=c){
    TRACKMOUSEEVENT track{sizeof(track),TME_LEAVE,c,0};TrackMouseEvent(&track);
    p->hover=c;InvalidateRect(c,nullptr,FALSE);
  }
  if(m==WM_MOUSELEAVE){if(p->hover==c)p->hover=nullptr;InvalidateRect(c,nullptr,FALSE);}
  if(m==WM_SETFOCUS || m==WM_KILLFOCUS){InvalidateRect(c,nullptr,FALSE);InvalidateRect(p->h,nullptr,FALSE);}
  return DefSubclassProc(c,m,w,l);
}

static LRESULT CALLBACK proc(HWND h,UINT m,WPARAM w,LPARAM l){
  auto p=reinterpret_cast<Picker*>(GetWindowLongPtrW(h,GWLP_USERDATA));
  if(!p)return DefWindowProcW(h,m,w,l);
  switch(m){
  case WM_ERASEBKGND:return TRUE;
  case WM_PAINT:{PAINTSTRUCT ps{};HDC dc=BeginPaint(h,&ps);p->paint(dc);EndPaint(h,&ps);return 0;}
  case WM_PRINTCLIENT:p->paint(HDC(w));return 0;
  case WM_DRAWITEM:{auto& a=*reinterpret_cast<DRAWITEMSTRUCT*>(l);p->button(a.hwndItem,a.hDC,(a.itemState&ODS_SELECTED)!=0);return TRUE;}
  case WM_CTLCOLOREDIT:case WM_CTLCOLORSTATIC:{
    int id=GetDlgCtrlID(HWND(l));HDC dc=HDC(w);
    auto back=id==Path || id==Password || id==Repeat?field:panel;
    SetBkColor(dc,back);SetDCBrushColor(dc,back);
    SetTextColor(dc,id==Warning?RGB(255,209,139):id==Status?(p->done?accent:danger):id==Where || id==Note?secondary:ink);
    return LRESULT(GetStockObject(DC_BRUSH));}
  case WM_LBUTTONDOWN:{
    POINT pt{GET_X_LPARAM(l),GET_Y_LPARAM(l)};
    for(int i=0;i<3;++i)if(PtInRect(&p->boxes[i],pt))SetFocus(p->get(i==0?Path:i==1?Password:Repeat));
    if(pt.y<p->px(40)){ClientToScreen(h,&pt);SendMessageW(h,WM_NCLBUTTONDOWN,HTCAPTION,MAKELPARAM(pt.x,pt.y));}
    return 0;}
  case WM_DPICHANGED:p->arrange();return 0;
  case WM_COMMAND:{
    int id=LOWORD(w);
    if(!l || HWND(l)!=p->get(id) || p->busy || p->arranging)return 0;
    if(HIWORD(w)==BN_CLICKED)p->action(id);
    else if(HIWORD(w)==EN_CHANGE && !p->error.empty()){p->error.clear();p->arrange();}
    return 0;}
  case WM_CLOSE:if(!p->busy)DestroyWindow(h);return 0;
  case WM_DESTROY:p->busy=true;p->clear();return 0;
  case WM_NCDESTROY:
    SetWindowLongPtrW(h,GWLP_USERDATA,0);p->h=nullptr;
    PostThreadMessageW(GetCurrentThreadId(),WM_NULL,0,0);break; // also wake a sent BM_CLICK
  }
  return DefWindowProcW(h,m,w,l);
}

inline bool show(HWND owner,bool opening){
  static bool showing=false;
  if(showing || (owner && !IsWindowEnabled(owner)))return false;
  WNDCLASSW wc{};wc.hInstance=GetModuleHandleW(nullptr);wc.lpfnWndProc=proc;
  wc.lpszClassName=cls;wc.hCursor=LoadCursorW(nullptr,IDC_ARROW);
  wc.hIcon=LoadIconW(wc.hInstance,MAKEINTRESOURCEW(1));
  if(!RegisterClassW(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS)return false;
  Picker p;p.owner=owner;p.opening=opening;
  RECT pos{};if(owner)GetWindowRect(owner,&pos);
  p.h=CreateWindowExW(owner?WS_EX_TOOLWINDOW:WS_EX_APPWINDOW,cls,L"Переносная папка",WS_POPUP|WS_CLIPCHILDREN,
                      pos.left,pos.top,1,1,owner,nullptr,wc.hInstance,nullptr);
  if(!p.h)return false;
  SetWindowLongPtrW(p.h,GWLP_USERDATA,LONG_PTR(&p));
  if(!p.controls()){DestroyWindow(p.h);return false;}
  showing=true;
  p.arrange();
  if(owner)EnableWindow(owner,FALSE);
  if(p.h){ShowWindow(p.h,SW_SHOW);SetFocus(p.get(Path));}
  MSG msg{};
  while(p.h){
    int result=GetMessageW(&msg,nullptr,0,0);
    if(result<=0){if(!result)PostQuitMessage(int(msg.wParam));break;}
    if(msg.message>=WM_KEYFIRST && msg.message<=WM_KEYLAST){
      if(owner && msg.hwnd==owner)continue;
      if(p.h && (msg.hwnd==p.h || IsChild(p.h,msg.hwnd))){
        if(msg.message==WM_KEYDOWN){
          if(msg.wParam==VK_ESCAPE){p.action(Close);continue;}
          if(msg.wParam==VK_TAB){SetFocus(GetNextDlgTabItem(p.h,msg.hwnd,GetKeyState(VK_SHIFT)<0));continue;}
          if(msg.wParam==VK_RETURN){
            int id=GetDlgCtrlID(msg.hwnd);
            if(!(msg.lParam&(1L<<30)))SendMessageW(p.get(id==Path || id==Password || id==Repeat?Submit:id),BM_CLICK,0,0);
            continue;
          }
        }
      }
    }
    TranslateMessage(&msg);DispatchMessageW(&msg);
  }
  if(p.h)DestroyWindow(p.h);
  if(owner && IsWindow(owner)){
    EnableWindow(owner,TRUE);
    if(GetActiveWindow()==owner || !GetActiveWindow()){SetActiveWindow(owner);SetFocus(owner);}
  }
  showing=false;
  return p.success;
}
} // namespace portable_ui
