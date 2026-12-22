// Included by window.cpp. One UI thread / window; never owns a Tab or a PTY.
#pragma once
#include <uxtheme.h>

extern "C" {
void *vp_update_new(int portable);
void vp_update_exit(void *);
void vp_update_drop(void *);
int vp_update_prefs(void *);
int vp_update_config(void *, int flags);
int vp_update_check(void *, int automatic);
int vp_update_download(void *, const wchar_t *folder);
void vp_update_cancel(void *);
int vp_update_skip(void *);
int vp_update_state(void *);
int vp_update_install_state(void *);
int vp_update_arm(void *, int enable);
int vp_update_percent(void *);
int vp_update_text(void *, int field, wchar_t *out, int cap);
}

namespace updates_ui {
using std::wstring;
using portable_ui::fill;
using portable_ui::text;
using portable_ui::frame;
constexpr UINT Open = 50062;
constexpr UINT_PTR Schedule = 5120, Poll = 5121;
constexpr wchar_t Class[] = L"VulporynUpdates";
enum Control { Panel = 5100, Action, Later, More, Title, Close, Info, Auto, Pre, Again, Skip };
enum State { Idle, Checking, Latest, Available, Downloading, Downloaded, Failed };
enum Install { Unsigned, Eligible, Armed, Manual };
enum Field { Installed, Offered, Size, Changes, Error, Path, Filename };
constexpr COLORREF surface = RGB(24,33,50), line = RGB(63,82,111), ink = RGB(229,237,249),
                   soft = RGB(190,205,227), accent = RGB(92,222,178), dark = RGB(12,26,34);
static void *model;
static HWND box;
static HFONT normal, strong, sizeFont;
static int dpi, flags, state, percent, install;
static bool expanded, automatic, picking, cancelling, retryDownload;
static WPARAM held;
static wstring heading, version, detail, problem;
static HWND get(int id) { return GetDlgItem(box, id); }
static int px(int n) { return MulDiv(n, dpi, 96); }
static bool busy() { return state == Checking || state == Downloading; }
static bool canInstall() { return install == Eligible || install == Armed; }
static wstring field(int n) {
  wstring s(n == Path ? 32769 : 4096, L'\0');
  int count = model ? vp_update_text(model, n, s.data(), int(s.size())) : 0;
  if (count < 0 || count >= int(s.size())) return {};
  s.resize(count);
  return s;
}
static void clearFonts() {
  for (auto f : {normal, strong, sizeFont}) if (f) DeleteObject(f);
  normal = strong = sizeFont = nullptr;
  dpi = 0;
}
static void arrange(HWND h) {
  if (!box || IsIconic(h)) return;
  if (dpi != int(GetDpiForWindow(h))) {
    clearFonts();
    dpi = int(GetDpiForWindow(h));
    auto font = [](int height, int weight) {
      return CreateFontW(-px(height),0,0,0,weight,FALSE,FALSE,FALSE,DEFAULT_CHARSET,
                         0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");
    };
    normal = font(13, FW_NORMAL);
    strong = font(13, FW_SEMIBOLD);
    sizeFont = font(12, FW_NORMAL);
    for (int i = Action; i <= Skip; ++i)
      SendMessageW(get(i), WM_SETFONT, WPARAM(normal), FALSE);
  }
  RECT r{};
  GetClientRect(h, &r);
  const int margin = px(7), width = std::min(px(254), int(r.right) - 2*margin);
  const int height = std::min(px(expanded ? 266 : 68), int(r.bottom) - px(30) - 2*margin);
  if (width <= 0 || height <= 0) return;
  SetWindowPos(box, HWND_TOP, r.right - width - margin, r.bottom - height - margin,
               width, height, SWP_NOACTIVATE);
  const int pad = px(9), right = width - pad, icon = px(25), inner = width - 2*pad;
  auto place = [](int id, bool visible, int x, int y, int w, int height) {
    SetWindowPos(get(id), nullptr, x, y, std::max(1,w), std::max(1,height),
                 SWP_NOACTIVATE | SWP_NOZORDER | (visible ? SWP_SHOWWINDOW : SWP_HIDEWINDOW));
  };
  place(Title,true,pad,px(5),inner-icon,icon);
  place(Close,true,right-icon,px(5),icon,icon);
  const int primary = std::min(px(canInstall() ? 166 : 92),inner-icon-px(4));
  place(Action,true,pad,px(34),primary,px(26));
  place(Later,state == Available && inner >= px(180),pad+primary+px(7),px(34),px(56),px(26));
  place(More,!busy(),right-icon,px(34),icon,px(26));
  const bool skip = state == Available && !portable::active();
  // Fit at the terminal's 210-DIP minimum height without changing its grid.
  const bool shortPanel = height < px(190);
  const int base = height-px(shortPanel ? 28 : 31);
  const int infoTop = px(shortPanel ? 69 : 73), row = px(shortPanel ? 20 : 22);
  const bool settings = expanded && install != Armed;
  const int infoBottom = install == Armed ? height-pad : base-2*row-px(3);
  place(Info,expanded,pad,infoTop,inner,infoBottom-infoTop);
  place(Auto,settings,pad,base-2*row-px(2),inner,row);
  place(Pre,settings,pad,base-row-px(2),inner,row);
  const int again = skip ? std::min(px(91),inner*2/5) : inner;
  place(Again,settings,pad,base,again,px(24));
  place(Skip,expanded && skip,pad+again+px(4),base,inner-again-px(4),px(24));
  InvalidateRect(box, nullptr, TRUE);
}
static void draw(const DRAWITEMSTRUCT &d) {
  RECT r = d.rcItem;
  HDC dc = d.hDC;
  int id = int(d.CtlID);
  bool primary = id == Action && !busy();
  auto bgColor = (d.itemState & ODS_SELECTED) ? RGB(50,74,96) :
                 primary ? accent : id == Again || id == Skip ? RGB(35,48,70) : surface;
  fill(dc,r,surface);
  if (bgColor != surface) {
    auto oldPen = SelectObject(dc, GetStockObject(NULL_PEN));
    auto oldBrush = SelectObject(dc, GetStockObject(DC_BRUSH));
    SetDCBrushColor(dc,bgColor);
    RoundRect(dc,0,0,r.right+1,r.bottom+1,px(8),px(8));
    SelectObject(dc,oldBrush);
    SelectObject(dc,oldPen);
  }
  if (id == Title) {
    auto segment = [&](const wstring &s, HFONT f, COLORREF color, int gap) {
      if (s.empty() || r.left >= r.right) return;
      text(dc,r,f,s.c_str(),color);
      SIZE extent{};
      auto old = SelectObject(dc,f);
      GetTextExtentPoint32W(dc,s.c_str(),int(s.size()),&extent);
      SelectObject(dc,old);
      r.left += extent.cx + px(gap);
    };
    segment(heading,strong,state == Failed || !problem.empty() ? portable_ui::danger : ink,5);
    segment(version,strong,accent,9);
    segment(detail,sizeFont,soft,0);
  } else if (id == Close || id == More) {
    int x = r.right/2, y = r.bottom/2, n = px(5);
    auto pen = CreatePen(PS_SOLID,px(1),soft);
    auto old = SelectObject(dc,pen);
    if (id == Close) {
      MoveToEx(dc,x-n,y-n,nullptr); LineTo(dc,x+n+1,y+n+1);
      MoveToEx(dc,x-n,y+n,nullptr); LineTo(dc,x+n+1,y-n-1);
    } else {
      auto brush = SelectObject(dc,GetStockObject(DC_BRUSH));
      SetDCBrushColor(dc,soft);
      for (int a : {x-n,x,x+n}) Ellipse(dc,a-px(1),y-px(1),a+px(2),y+px(2));
      SelectObject(dc,brush);
    }
    SelectObject(dc,old);
    DeleteObject(pen);
  } else {
    wchar_t label[80]{};
    GetWindowTextW(d.hwndItem,label,80);
    text(dc,r,normal,label,bgColor == accent ? dark : ink,DT_CENTER);
  }
  if (d.itemState & ODS_FOCUS) {
    r = d.rcItem;
    InflateRect(&r,-px(1),-px(1));
    frame(dc,r,primary ? dark : RGB(136,220,255));
  }
}
static void refresh(HWND h) {
  if (!box) return;
  heading = L"Vulporyn";
  version.clear();
  detail.clear();
  LPCWSTR action = L"Проверить";
  switch (state) {
  case Checking: heading = L"Проверяем…"; break;
  case Latest: heading = L"Версия актуальна"; detail = field(Installed); break;
  case Available:
    heading = L"Обновление"; version = field(Offered); detail = field(Size);
    action = L"Скачать ZIP"; break;
  case Downloading:
    heading = L"Загрузка ZIP"; detail = std::to_wstring(percent) + L" %"; break;
  case Downloaded:
    action = L"Путь к ZIP";
    if (canInstall() || install == Manual) {
      heading = install == Armed ? L"Установка при выходе" : L"Подпись проверена";
      if (install != Armed) version = field(Offered);
      if (install == Eligible) action = L"Обновить при выходе";
      if (install == Armed) action = L"Отменить обновление";
    } else {
      heading = L"Без подписи";
      detail = L"SHA-256 совпал";
    }
    break;
  case Failed:
    heading = field(Error);
    if (heading.empty()) heading = L"Не удалось проверить";
    action = retryDownload ? L"Скачать ZIP" : L"Повторить"; break;
  default: version = field(Installed); break;
  }
  if (busy()) action = cancelling ? L"Отмена…" : L"Отменить";
  if (!problem.empty()) { heading = problem; version.clear(); detail.clear(); }
  if (!model) heading = L"Проверка недоступна";
  SetWindowTextW(get(Action),action);
  SetWindowTextW(get(More),state == Downloaded ? L"Путь к ZIP и подробности" : L"Изменения и настройки");
  EnableWindow(get(Action),model && !cancelling);
  EnableWindow(get(Title),!busy());
  SetWindowTextW(get(Title),(heading + L" " + version + L" " + detail).c_str());
  SendMessageW(get(Auto),BM_SETCHECK,flags & 1,0);
  SendMessageW(get(Pre),BM_SETCHECK,(flags >> 1) & 1,0);
  const bool settings = model && install != Armed;
  EnableWindow(get(Auto),settings && !portable::active());
  EnableWindow(get(Pre),settings);
  EnableWindow(get(Again),settings);
  if (expanded) {
    wstring info;
    if (state == Downloaded) {
      info = field(Path) + L"\r\n";
      if (canInstall() || install == Manual) info += L"Подпись проверена. SHA-256 совпал. ";
      else info += L"SHA-256 подтверждает целостность, а не цифровую подпись. ";
      if (!canInstall()) info += L"Установка вручную.";
      if (install == Armed) info += L"Установка " + field(Offered) + L" при выходе. Закрытие панели не отменяет обновление.";
      info += L"\r\n";
    }
    if (!problem.empty()) info += problem + L"\r\n";
    if (state == Failed) info += field(Error) + L"\r\n";
    if (state == Available) {
      info += L"Что нового в " + field(Offered) + L"\r\n";
      // Plain, non-interactive EDIT. Never interpret release text as markup or links.
      for (wchar_t c : field(Changes)) {
        if (c == L'\n') info += L"\r\n";
        else if (c >= L' ' && !(c >= 0x7f && c <= 0x9f) && !(c >= 0x202a && c <= 0x202e)
                 && !(c >= 0x2066 && c <= 0x2069)) info += c;
      }
      info += L"\r\n";
    }
    info += L"Установлена " + field(Installed) + L". Проверка через GitHub.";
    if (portable::active()) info += L" В переносном режиме проверка вручную, настройки до закрытия.";
    else if (!(flags & 1)) info += L" Без фоновых запросов.";
    SetWindowTextW(get(Info),info.c_str());
  }
  arrange(h);
  RedrawWindow(box,nullptr,nullptr,RDW_INVALIDATE | RDW_ALLCHILDREN);
}
static void hide(HWND h) {
  if (IsChild(box,GetFocus())) SetFocus(h);
  ShowWindow(box,SW_HIDE);
  expanded = false;
  automatic = false;
  problem.clear();
}
static bool create(HWND h);
static void schedule(HWND h, UINT delay = 15000) {
  KillTimer(h,Schedule);
  if (model && install != Armed && !portable::active() && (flags & 1)) SetTimer(h,Schedule,delay,nullptr);
}
static void sample(HWND h) {
  const int oldState = state;
  state = vp_update_state(model);
  install = state == Downloaded ? vp_update_install_state(model) : Unsigned;
  // A press on Cancel may span the asynchronous switch to Install. Drop
  // that button's pending click before exposing a different action.
  if (oldState == Downloading && canInstall() && box && GetCapture() == get(Action))
    SendMessageW(get(Action),WM_CANCELMODE,0,0);
  if (busy()) {
    const int progress = state == Downloading ? vp_update_percent(model) : 0;
    if (oldState == state && percent == progress) return;
    percent = progress;
  } else {
    KillTimer(h,Poll);
    cancelling = false;
    if (state == Failed && !automatic) expanded = true;
  }
  const bool notify = automatic && state == Available;
  if (!busy()) automatic = false;
  if (notify && !box && !create(h)) return;
  if (notify || IsWindowVisible(box)) refresh(h);
  if (notify) ShowWindow(box,SW_SHOWNOACTIVATE);
}
static void begin(HWND h, int result, bool background = false, bool download = false) {
  if (result == 0) return; // already busy or automatic reservation declined
  if (result < 0 && background) { state = vp_update_state(model); install = Unsigned; return; }
  retryDownload = download;
  automatic = background;
  expanded = false;
  problem.clear();
  if (result > 0) SetTimer(h,Poll,150,nullptr);
  else if (vp_update_state(model) != Failed) problem = L"Не удалось начать проверку";
  sample(h);
}
static bool timer(HWND h, WPARAM id) {
  if (id == Poll) {
    if (model && busy()) sample(h);
    return true;
  }
  if (id != Schedule) return false;
  if (model && install != Armed && !portable::active() && (flags & 1)) {
    // The backend owns the cross-window daily reservation. Never replace a
    // visible offer or change the action underneath a pending folder picker.
    schedule(h,15 * 60 * 1000);
    if (!busy() && !picking && !IsWindowVisible(box) && IsWindowEnabled(h)) {
      int previous = flags;
      int result = vp_update_check(model,1);
      flags = vp_update_prefs(model);
      begin(h,result,true);
      if (!result && ((previous ^ flags) & 2) && state != Downloaded) state = Idle;
      if (!(flags & 1)) KillTimer(h,Schedule);
    }
  }
  return true;
}
static HRESULT chooseFolder(HWND h, wstring &folder) {
  ComPtr<IFileOpenDialog> picker;
  HRESULT hr = CoCreateInstance(CLSID_FileOpenDialog,nullptr,CLSCTX_INPROC_SERVER,IID_PPV_ARGS(&picker));
  FILEOPENDIALOGOPTIONS options{};
  if (SUCCEEDED(hr)) hr = picker->GetOptions(&options);
  if (SUCCEEDED(hr)) hr = picker->SetOptions(options | FOS_PICKFOLDERS | FOS_FORCEFILESYSTEM |
                                FOS_PATHMUSTEXIST | FOS_NOCHANGEDIR | FOS_DONTADDTORECENT);
  const auto title = L"Локальная папка для " + field(Filename);
  if (SUCCEEDED(hr)) hr = picker->SetTitle(title.c_str());
  if (SUCCEEDED(hr)) hr = picker->Show(h);
  ComPtr<IShellItem> item;
  if (SUCCEEDED(hr)) hr = picker->GetResult(&item);
  PWSTR name = nullptr;
  if (SUCCEEDED(hr)) hr = item->GetDisplayName(SIGDN_FILESYSPATH,&name);
  if (SUCCEEDED(hr) && name) folder = name;
  CoTaskMemFree(name);
  return hr;
}
static void download(HWND h) {
  picking = true;
  wstring folder;
  HRESULT hr = chooseFolder(h,folder);
  picking = false;
  if (!model || !box || !IsWindowVisible(box) || hr == HRESULT_FROM_WIN32(ERROR_CANCELLED)) return;
  auto type = folder.size() >= 3 && folder[1] == L':' && folder[2] == L'\\'
                ? GetDriveTypeW(folder.substr(0,3).c_str()) : DRIVE_UNKNOWN;
  if (FAILED(hr) || !(type == DRIVE_FIXED || type == DRIVE_REMOVABLE || type == DRIVE_RAMDISK)) {
    problem = L"Выберите локальную папку";
    refresh(h);
    return;
  }
  begin(h,vp_update_download(model,folder.c_str()),false,true);
}
static void click(HWND h, int id) {
  if (picking) return;
  if (id == Close || id == Later) return hide(h);
  if (busy()) {
    if (id == Action && !cancelling) {
      cancelling = true;
      vp_update_cancel(model);
      sample(h);
      if (busy()) { SetFocus(get(Close)); refresh(h); }
    }
    return;
  }
  problem.clear();
  const bool path = id == Action && state == Downloaded && !canInstall();
  if (id == Title || id == More || path) {
    expanded = path || !expanded;
    refresh(h);
    if (expanded && state == Downloaded) {
      SetFocus(get(Info));
      SendMessageW(get(Info),EM_SETSEL,0,LPARAM(field(Path).size()));
    }
    return;
  }
  if (!model) return;
  if (id == Action && state == Downloaded && canInstall()) {
    const bool enable = install == Eligible;
    if (vp_update_arm(model,enable) != 1)
      problem = enable ? L"Не удалось запланировать" : L"Не удалось отменить";
    install = vp_update_install_state(model);
    schedule(h);
    refresh(h);
    return;
  }
  if (install == Armed) return;
  if (id == Auto || id == Pre) {
    const int next = flags ^ (id == Auto ? 1 : 2);
    if (!vp_update_config(model,next)) problem = L"Настройки не сохранены";
    else {
      flags = vp_update_prefs(model);
      if (id == Auto) schedule(h);
      if (id == Pre && state != Downloaded) state = Idle;
      if (state == Downloaded) install = vp_update_install_state(model);
    }
    refresh(h);
  } else if (id == Skip && state == Available && !portable::active()) {
    if (vp_update_skip(model)) {
      flags = vp_update_prefs(model);
      schedule(h);
      state = Idle;
      hide(h);
    }
    else { problem = L"Не удалось пропустить версию"; refresh(h); }
  } else if (id == Action || id == Again) {
    if (IsChild(box,GetFocus())) SetFocus(get(Action));
    if (id == Action && (state == Available || (state == Failed && retryDownload))) return download(h);
    begin(h,vp_update_check(model,0));
  }
}
static LRESULT CALLBACK proc(HWND b, UINT m, WPARAM w, LPARAM l) {
  switch (m) {
  case WM_COMMAND:
    if (l && HIWORD(w) == BN_CLICKED && HWND(l) == get(LOWORD(w)) &&
        IsWindowVisible(HWND(l)) && IsWindowEnabled(HWND(l))) click(GetParent(b),LOWORD(w));
    return 0;
  case WM_DRAWITEM: draw(*reinterpret_cast<const DRAWITEMSTRUCT *>(l)); return TRUE;
  case WM_CTLCOLORSTATIC: case WM_CTLCOLORBTN: {
    auto dc = HDC(w);
    SetBkColor(dc,surface); SetTextColor(dc,ink); SetDCBrushColor(dc,surface);
    return LRESULT(GetStockObject(DC_BRUSH));
  }
  case WM_ERASEBKGND: return 1;
  case WM_PAINT: {
    PAINTSTRUCT ps{};
    auto dc = BeginPaint(b,&ps);
    RECT r{}; GetClientRect(b,&r);
    fill(dc,r,surface); frame(dc,r,line);
    if (expanded) fill(dc,{1,px(67),r.right-1,px(68)},line);
    if (state == Downloading) {
      RECT track{px(9),px(62),r.right-px(9),px(65)};
      fill(dc,track,line);
      track.right = track.left + MulDiv(track.right-track.left,percent,100);
      fill(dc,track,accent);
    }
    EndPaint(b,&ps);
    return 0;
  }
  case WM_CLOSE: hide(GetParent(b)); return 0;
  case WM_NCDESTROY: box = nullptr; clearFonts(); break;
  }
  return DefWindowProcW(b,m,w,l);
}
static bool create(HWND h) {
  WNDCLASSW wc{};
  wc.hInstance = GetModuleHandleW(nullptr);
  wc.lpfnWndProc = proc;
  wc.lpszClassName = Class;
  wc.hCursor = LoadCursorW(nullptr,IDC_ARROW);
  if (!RegisterClassW(&wc) && GetLastError() != ERROR_CLASS_ALREADY_EXISTS) return false;
  box = CreateWindowExW(0,Class,L"Обновления",WS_CHILD | WS_CLIPCHILDREN | WS_CLIPSIBLINGS,
                        0,0,0,0,h,HMENU(INT_PTR(Panel)),wc.hInstance,nullptr);
  if (!box) return false;
  const wchar_t *labels[] = {L"Проверить",L"Позже",L"Изменения и настройки",L"Vulporyn",L"Закрыть",L"",
                             L"Проверять раз в сутки",L"Предварительные версии",L"Проверить",L"Пропустить версию"};
  for (int id = Action; id <= Skip; ++id) {
    bool check = id == Auto || id == Pre;
    DWORD style = id == Info ? ES_MULTILINE | ES_READONLY | ES_AUTOVSCROLL | WS_VSCROLL :
                  check ? BS_AUTOCHECKBOX : BS_OWNERDRAW;
    HWND c = CreateWindowExW(0,id == Info ? L"EDIT" : L"BUTTON",labels[id-Action],
                             WS_CHILD | WS_TABSTOP | style,0,0,0,0,box,HMENU(INT_PTR(id)),wc.hInstance,nullptr);
    if (!c) { DestroyWindow(box); return false; }
    if (check) SetWindowTheme(c,L"",L"");
    if (id == Info) SetWindowTheme(c,L"DarkMode_Explorer",nullptr);
  }
  return true;
}
static void open(HWND h) {
  if (picking || !IsWindowEnabled(h) || (!box && !create(h))) return;
  automatic = false;
  expanded = false;
  refresh(h);
  ShowWindow(box,SW_SHOWNOACTIVATE);
  SetFocus(get(!model || cancelling ? Close : Action));
}
static bool filter(HWND h, MSG &msg) {
  if (held && msg.wParam == held) {
    if (msg.message == WM_KEYUP) held = 0;
    else if (msg.message == WM_KEYDOWN) {
      // A repeated Enter must neither click a newly enabled action nor reach
      // the terminal when a button closes the panel before key-up.
      if ((msg.lParam & (1L << 30)) && (msg.hwnd == h || (box && IsChild(box,msg.hwnd)))) return true;
      held = 0;
    }
  }
  if (!box || !IsChild(box,msg.hwnd) || msg.message != WM_KEYDOWN) return false;
  if (!IsWindowVisible(msg.hwnd) || msg.hwnd != GetFocus()) return true;
  const auto k = msg.wParam;
  if (k == VK_TAB) {
    if (auto next = GetNextDlgTabItem(box,msg.hwnd,GetKeyState(VK_SHIFT) < 0)) SetFocus(next);
    return true;
  }
  if (k == VK_ESCAPE || k == VK_RETURN || k == VK_SPACE) {
    if (msg.lParam & (1L << 30)) return true;
    held = k;
    if (k == VK_ESCAPE) {
      if (expanded) { SetFocus(get(More)); click(h,More); }
      else hide(h);
    } else if (msg.hwnd != get(Info)) SendMessageW(msg.hwnd,BM_CLICK,0,0);
    return true;
  }
  return false;
}
static void start(HWND h) {
  model = vp_update_new(portable::active());
  flags = model ? vp_update_prefs(model) : 0;
  schedule(h);
}
static void stop(HWND h) {
  KillTimer(h,Schedule);
  KillTimer(h,Poll);
  if (model && busy()) vp_update_cancel(model);
}
// Only the outer message loop can confirm clean shutdown. Rust consumes the
// in-memory plan after window_main returns; closing this panel never does.
static void finish(bool clean) {
  if (model) {
    if (clean) vp_update_exit(model);
    vp_update_drop(model);
  }
  model = nullptr;
}
} // namespace updates_ui
