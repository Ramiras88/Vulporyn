#define VULPORYN_FILES_OVERLAY
#include "window_state.h"
#include "ssh_client.h"
#include "portable.h"
#include "portable_ui.inl"
#include "updates_ui.inl"
extern "C" const wchar_t* ssh_program(bool force) noexcept {
  try { return vpclient::client(force).selected.c_str(); }
  catch (...) { return L""; }
}
#include "workspaces.h"
#include "files_ui.h"
#include "transfers.h"
#include "completion_ui.inl"
#include "commands.h"
#include "commands_target.inl"
#include "monitor_ui.inl"
namespace history_ui { static void dismiss(); static void relayout(); }
namespace commands_ui { void dismiss(); bool showing(); }
namespace retry_ui {
static void sync(HWND, bool);
static void interrupt(HWND);
static bool paint(const Remote &, Tab *, const Area &, bool);
}
static constexpr UINT OpenCommands = 50025;
static constexpr UINT ToggleSuggestions = 50026, TabSuggestions = 50027;
namespace suggest_ui { static void reset(HWND); }
// All input and lock transitions are serialized on the UI thread. A Tab*
// identifies a pane; its enclosing Page owns the lock, even after reordering.
static constexpr UINT ToggleLock = 50024;
static constexpr UINT_PTR LockTimer = 24;
static constexpr unsigned amber = 0xf5c77e;
static wchar_t highSurrogate = 0;
bool tabInputLocked(const Tab *tab) {
  if (tab)
    for (const auto &page : tabs)
      if (page.p == tab || page.other == tab)
        return page.viewOnly;
  return true; // stale pane or retired transfer target
}
static bool rejectInput(HWND h) {
  if (tabs.empty()) return true;
  auto &page = tabs[active];
  if (!page.viewOnly) return false;
  page.lockNoticeUntil = GetTickCount64() + 1500;
  SetTimer(h, LockTimer, 1500, nullptr);
  InvalidateRect(h, nullptr, FALSE);
  return true;
}
extern "C" void vp_write_input(Tab *, const wchar_t *, size_t, bool);
extern "C" void send_text(Tab *tab, const wchar_t *s, size_t n, bool paste) {
  if (paste) suggest_ui::reset(wnd.load());
  // Shift-drop can intentionally target the unfocused half of this page.
  if (tab && !tabs.empty() && (tabs[active].p == tab || tabs[active].other == tab) &&
      !rejectInput(wnd.load()))
    vp_write_input(tab, s, n, paste);
}
static void toggleLock(HWND h) {
  history_ui::dismiss();
  suggest_ui::reset(h);
  if (commands_ui::showing()) commands_ui::dismiss();
  if (tabs.empty() || !IsWindowEnabled(h) || editor) return;
  auto &page = tabs[active];
  if (!page.viewOnly && (tabLockBusy(page.p) || (page.other && tabLockBusy(page.other)))) {
    MessageBoxW(h, L"Завершите передачу или закройте редактор файлов и повторите попытку.",
                L"Блокировка не включена", MB_OK | MB_ICONINFORMATION);
    return;
  }
  highSurrogate = 0;
  page.lockNoticeUntil = 0;
  page.viewOnly = !page.viewOnly;
  if (page.viewOnly && (monitor_ui::get(page.p) || monitor_ui::get(page.other))) layout(h);
  retry_ui::interrupt(h);
  retry_ui::sync(h,false);
  files::hover = nullptr;
  if (GetCapture() == h) ReleaseCapture();
  files_sync(h);
  InvalidateRect(h, nullptr, FALSE);
}
static void lockItem(HMENU menu) {
  if (!tabs.empty())
    AppendMenuW(menu, MF_STRING, ToggleLock,
                tabs[active].viewOnly ? L"Снять блокировку" : L"Только просмотр");
}
extern "C" const wchar_t* directory_hint(Tab*,bool);
bool ssh_wide_editor();
void ssh_set_wide_editor(HWND,bool);
extern "C" bool files_target(const Tab*,void*);
// Rust keeps argv and guard alive only through this callback. The UI duplicates
// these temporary handles again when it takes ownership of the session list.
struct CapturedFiles {
  std::vector<FilesTarget> list;
  bool capture(Tab *tab, bool listing = false) {
    if (!tab || (!listing && tabInputLocked(tab)) || stopped(tab) || !files_target(tab, this))
      return false;
    list.back().tab = tab;
    list.back().hint = directory_hint(tab, true);
    return true;
  }
  ~CapturedFiles(){for(auto& x:list) if(x.guard) CloseHandle(x.guard);}
};
extern "C" bool files_collect(void* out,const wchar_t* label,const wchar_t* const* args,int n,
                              const wchar_t* const* vars,int m,HANDLE guard) noexcept {
  try {
    auto& list=static_cast<CapturedFiles*>(out)->list;
    if(!guard || WaitForSingleObject(guard,0)!=WAIT_TIMEOUT)return false;
    FilesTarget t; t.label=label;
    for(int i=0;i<n;++i)t.args.emplace_back(args[i]);
    for(int i=0;i<m;++i)t.env.emplace_back(vars[i]);
    list.emplace_back(std::move(t));
    if(!DuplicateHandle(GetCurrentProcess(),guard,GetCurrentProcess(),&list.back().guard,SYNCHRONIZE|PROCESS_QUERY_LIMITED_INFORMATION,FALSE,0)){
      list.pop_back();return false;
    }
    return true;
  }catch(...){return false;}
}
bool files_resolve(const Tab *tab, FilesTarget &target, bool listing) {
  if (!tab)
    return false;
  for (const auto &page : tabs) {
    for (Tab *live : {page.p, page.other}) {
      if (live != tab)
        continue;
      CapturedFiles c;
      if (!c.capture(live, listing))
        return false;
      // Transfer the callback's duplicated handle to the caller.
      target = std::move(c.list.back());
      c.list.back().guard = nullptr;
      return true;
    }
  }
  return false;
}
// Rebinding is requested by an explicit resume click, never by tab selection.
// Compare the entire frozen argument vector and environment, not a title or PID.
HANDLE files_reconnect(const std::vector<std::wstring>& args, std::vector<std::wstring> env,
                       const Tab*& bound) {
  CapturedFiles live;
  if(tabs.empty() || !live.capture(cur()))return nullptr;
  auto& now=live.list.back();
  std::sort(env.begin(),env.end());
  std::sort(now.env.begin(),now.env.end());
  if(args!=now.args || env!=now.env)return nullptr;
  bound=now.tab;
  auto h=now.guard;now.guard=nullptr;return h;
}
static bool filesPanel(HWND owner, HWND panel) {
  wchar_t name[64]{};
  return panel && GetWindow(panel, GW_OWNER) == owner &&
         GetClassNameW(panel, name, 64) && !wcscmp(name, L"VulporynFiles");
}
static constexpr auto panelTab = L"Vulporyn.FilesTab";
static void browseFiles(HWND h, FileMode mode=FileMode::Browse){
  const bool listing = mode == FileMode::Browse || mode == FileMode::Dual;
  if (tabs.empty() || (!listing && rejectInput(h))) return;
  CapturedFiles c;
  if(!c.capture(cur(), listing)){
    fail(L"Откройте SSH через Ctrl+K или выполните ssh в локальной вкладке.");return;
  }
  if (!tabs[active].viewOnly)
    for(auto& page:tabs)for(Tab* tab:{page.p,page.other})
      if(tab != cur()) c.capture(tab);
  files_show(h,c.list,mode,mode==FileMode::Pick ? selection(cur()) : L"");
  // Expanded panels float independently of the split. Remember their origin
  // as an identity only; never dereference the property as a Tab pointer.
  HWND panel = GetActiveWindow();
  if (filesPanel(h, panel) && !GetPropW(panel, panelTab))
    SetPropW(panel, panelTab, cur());
}
static int tabAt(float x, float y);

extern "C" void notify_window() {
  auto h = wnd.load();
  if (h && !pending.exchange(true))
    PostMessage(h, Wake, 0, 0);
}
static void check(HRESULT hr) {
  if (FAILED(hr)) {
    fail(L"Не удалось запустить DirectWrite / Direct2D.");
    ExitProcess(2);
  }
}
static void reset() {
  brush.Reset();
  logo.Reset();
  rt.Reset();
}
static void init(HWND h) {
  RECT rc;
  GetClientRect(h, &rc);
  auto props = RenderTargetProperties(D2D1_RENDER_TARGET_TYPE_SOFTWARE);
  props.dpiX = props.dpiY = scale * 96;
  check(factory->CreateHwndRenderTarget(
      props, HwndRenderTargetProperties(h, SizeU(rc.right, rc.bottom)), &rt));
  check(rt->CreateSolidColorBrush(ColorF(jade), &brush));
  BITMAPINFO bi{};
  auto &b = bi.bmiHeader;
  b.biSize = sizeof b;
  b.biWidth = 64;
  b.biHeight = -64;
  b.biPlanes = 1;
  b.biBitCount = 32;
  void *pixels = nullptr;
  HDC dc = CreateCompatibleDC(nullptr);
  auto bm = CreateDIBSection(dc, &bi, DIB_RGB_COLORS, &pixels, nullptr, 0);
  if (bm) {
    auto old = SelectObject(dc, bm);
    ZeroMemory(pixels, 64 * 64 * 4);
    auto icon = (HICON)LoadImage(GetModuleHandle(nullptr), MAKEINTRESOURCE(1),
                                 IMAGE_ICON, 64, 64, LR_SHARED);
    DrawIconEx(dc, 0, 0, icon, 64, 64, 0, nullptr, DI_NORMAL);
    GdiFlush();
    check(rt->CreateBitmap(
        SizeU(64, 64), pixels, 256,
        BitmapProperties(PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM,
                                     D2D1_ALPHA_MODE_PREMULTIPLIED)),
        &logo));
    SelectObject(dc, old);
    DeleteObject(bm);
  }
  DeleteDC(dc);
}
static void box(float x, float y, float w, float h, unsigned c,
                float radius = 0) {
  brush->SetColor(ColorF(c));
  auto r = RectF(x, y, x + w, y + h);
  if (radius)
    rt->FillRoundedRectangle(RoundedRect(r, radius, radius), brush.Get());
  else
    rt->FillRectangle(r, brush.Get());
}
static void text(float x, float y, const wchar_t *s, unsigned c,
                 IDWriteTextFormat *f, float w = 500) {
  brush->SetColor(ColorF(c));
  rt->DrawText(s, (UINT32)wcslen(s), f, RectF(x, y, x + w, y + 26), brush.Get(),
               D2D1_DRAW_TEXT_OPTIONS_CLIP);
}
static bool editorFocused(HWND h, bool notify);
static bool singleShell(Tab *target);
static void redrawSuggestions(HWND h, bool now) {
  InvalidateRect(h, nullptr, FALSE);
  if (now) UpdateWindow(h);
}
#include "suggest_ui.inl"
static int capacity() { return std::max(1, int((W - 242) / 153)); }
static void reveal() {
  first = std::max(0, std::min({first, active, int(tabs.size()) - capacity()}));
  first = std::max(first, active - capacity() + 1);
}
static float plusX() {
  return 54 + 153.f * std::min(capacity(), int(tabs.size()) - first);
}
static int tabAt(float x, float y) {
  return y >= 0 && y < barHeight && x >= 54 && x < plusX()
             ? first + int((x - 54) / 153)
             : -1;
}
static void draw(HWND h) {
  if (!rt)
    init(h);
  rt->BeginDraw();
  rt->Clear(ColorF(bg));
  box(0, 0, W, barHeight, bar);
  if (logo)
    rt->DrawBitmap(logo.Get(), RectF(14, 2, 40, 28));
  reveal();
  for (int i = first; i < std::min(first + capacity(), int(tabs.size())); i++) {
    float x = 54.f + (i - first) * 153;
    const auto &remote = tabs[i].remote();
    const unsigned accent = remote && remote.color ? remote.color : jade;
    if (i == active) {
      box(x, 0, 149, barHeight, 0x202a3b);
      box(x + 14, barHeight - 2, 120, 2, accent);
    }
    if (tabs[i].viewOnly) {
      box(x + 14, 8, 9, 10, amber, 4);
      box(x + 16, 10, 5, 7, i == active ? 0x202a3b : bar, 2);
      box(x + 12, 14, 13, 9, amber, 2);
      box(x + 18, 17, 1, 3, bar);
    } else {
      text(x + 10, 7, remote ? L"\uE839" : L"\uE756",
           remote || i == active ? accent : muted, symbol.Get());
    }
    const int unread = tabs[i].unread;
    const bool prod = tabs[i].host[0].production || (tabs[i].other && tabs[i].host[1].production);
    std::wstring badge;
    if (prod) badge = std::wstring(L"PROD · ") + tabs[i].label();
    text(x + 34, 6, prod ? badge.c_str() : tabs[i].label(), prod ? amber : (i == active ? 0xe9f1fb : muted), ui.Get(),
         unread ? 65 : 83);
    if (unread) {
      box(x + 103, 8, 14, 14, unread == 1 ? jade : 0xff8b8a, 7);
      if (unread == 1)
        text(x + 103, 7, L"\uE73E", bar, symbol.Get(), 15);
      else
        text(x + 108, 5, L"!", bar, ui.Get(), 8);
    }
    text(x + 126, 5, L"×", muted, ui.Get());
  }
  text(plusX() + 7, 6, L"\uE710", muted, symbol.Get());
  text(plusX() + 31, 6, L"\uE70D", muted, symbol.Get());
  text(W - 120, 7, L"\uE921", muted, symbol.Get());
  text(W - 76, 7, IsZoomed(h) ? L"\uE923" : L"\uE922", muted, symbol.Get());
  text(W - 32, 7, L"\uE8BB", muted, symbol.Get());
  if (!tabs.empty()) {
    auto &page = tabs[active];
    for (int idx = 0; idx < (page.other ? 2 : 1); idx++) {
      const bool focused = page.second == bool(idx);
      auto pane = area(page, idx != 0);
      Tab *session = idx ? page.other : page.p;
      int cols = pane.nx(), rows = pane.ny();
      rt->PushAxisAlignedClip(
          RectF(pane.x, pane.y, pane.x + pane.w, pane.y + pane.h),
          D2D1_ANTIALIAS_MODE_ALIASED);
      size_t len = 0;
      auto a = cells(session, &len);
      for (int pass = 0; pass < 2; pass++)
        for (size_t i = 0; i < std::min(len, size_t(cols * rows)); ++i) {
          auto c = a[i];
          float x = pane.x + left + float(i % cols) * cw,
                y = pane.y + top - barHeight + float(i / cols) * ch;
          if (!pass) {
            unsigned color = (c.flags & 2) ? 0x355774 : c.bg;
            if (color != bg)
              box(x, y, cw, ch, color);
            continue;
          }
          if (c.ch > 32 && c.ch <= 0x10ffff) {
            wchar_t s[3] = {wchar_t(c.ch), 0, 0};
            if (c.ch > 65535) {
              auto v = c.ch - 65536;
              s[0] = wchar_t(0xd800 + (v >> 10));
              s[1] = wchar_t(0xdc00 + (v & 1023));
            }
            text(x, y, s, c.fg, (c.flags & 4) ? bold.Get() : mono.Get(),
                 cw * 2);
          }
          if (c.flags & 8)
            box(x, y + ch - 2, cw, 1, c.fg);
          if (focused && !page.viewOnly && (c.flags & 1))
            box(x, y + ch - 3, cw, 2, jade);
        }
      if (focused) suggest_ui::paint(h, session, pane, a, len);
      if (stopped(session)) {
        bool warning = false;
        if (page.host[idx]) {
          unsigned run = 0;
          for (size_t j = 0; j < len; j++) {
            run = a[j].ch == '@' ? run + 1 : 0;
            if (run >= 24) {
              warning = true;
              break;
            }
          }
        }
        if (!retry_ui::paint(page.host[idx],session,pane,warning)) {
          box(pane.x, pane.y + pane.h - 31, pane.w, 31, bar);
          text(pane.x + 10, pane.y + pane.h - 26,
               warning ? L"Предупреждение SSH · проверьте отпечаток сервера и "
                         L"права на ключ"
               : !page.host[idx].muxName.empty()
                   ? L"Связь с tmux закрыта · статус задачи неизвестен"
               : page.viewOnly && page.host[idx] ? L"SSH завершён · Только просмотр"
               : page.host[idx]
                   ? L"SSH завершён · ПКМ по вкладке → Переподключить"
                   : L"Сеанс завершён",
               warning ? 0xffbe70 : jade, ui.Get(), pane.w - 15);
        }
      }
      if (files::hover == session) {
        auto x = pane.x, y = pane.y, w = pane.w, d = pane.h;
        box(x, y, w, 3, jade);
        box(x, y + d - 3, w, 3, jade);
        box(x, y, 3, d, jade);
        box(x + w - 3, y, 3, d, jade);
        float s = std::min(w - 16, 410.f), cx = x + (w - s) / 2, cy = y + d / 2;
        box(cx, cy - 30, s, 60, 0x203b3d);
        text(cx + 12, cy - 24,
             files::pathMode ? L"Вставить локальный путь"
                             : L"Загрузить по SFTP",
             jade, ui.Get(), s - 24);
        text(cx + 12, cy,
             files::pathMode ? L"Только текст, без Enter"
                             : page.host[idx].address.c_str(),
             0xebf4f4, ui.Get(), s - 24);
      }
      rt->PopAxisAlignedClip();
      if (page.other && focused)
        box(pane.x + 2, pane.y, pane.w - 4, 2, jade);
    }
    if (page.other) {
      float k = splitPoint(page);
      auto color = dividing ? jade : 0x42546a;
      if (page.bottom)
        box(0, k - 1, W, 2, color);
      else
        box(k - 1, barHeight, 2, H - barHeight, color);
    }
    if (page.viewOnly && page.lockNoticeUntil > GetTickCount64()) {
      const float width = std::min(W - 16, 308.f);
      box(W - width - 8, H - 39, width, 31, 0x302a22, 6);
      text(W - width + 3, H - 34, L"Только просмотр · ПКМ по вкладке", amber, ui.Get(), width - 16);
    }
  }
  auto hr = rt->EndDraw();
  if (hr == D2DERR_RECREATE_TARGET) {
    suggest_ui::reset(h);
    reset();
    InvalidateRect(h, nullptr, FALSE);
  } else
    check(hr);
}
bool files_area(HWND owner, const Tab *tab, RECT *screen) {
  if (!owner || owner != wnd.load() || !tab || !screen || tabs.empty() || IsIconic(owner))
    return false;
  const auto &page = tabs[active];
  if (tab != page.p && tab != page.other)
    return false;
  const auto a = rawArea(page, tab == page.other);
  POINT origin{};
  if (!ClientToScreen(owner, &origin))
    return false;
  *screen = {origin.x + std::lround(a.x * scale),
             origin.y + std::lround(a.y * scale),
             origin.x + std::lround((a.x + a.w) * scale),
             origin.y + std::lround((a.y + a.h) * scale)};
  return !IsRectEmpty(screen);
}
static void layout(HWND h) {
  suggest_ui::reset(h);
  if (commands_ui::showing()) commands_ui::dismiss();
  RECT r;
  GetClientRect(h, &r);
  W = r.right / scale;
  H = r.bottom / scale;
  Area full{0, barHeight, W, H - barHeight};
  cols = full.nx();
  rows = full.ny();
  for (auto &t : tabs) {
    if (t.other) {
      float minimum = t.bottom
                          ? std::min(.5f, 75.f / std::max(1.f, pageBottom(t) - barHeight))
                          : std::min(.5f, 160.f / std::max(1.f, W));
      t.fraction = std::clamp(t.fraction, minimum, 1 - minimum);
    }
  }
  if (!monitor_ui::panes.empty()) monitor_ui::sync(h);
  files_sync(h);
  completion::arrange(h);
  retry_ui::sync(h,false);
  for (auto &t : tabs) {
    for (int i = 0; i < (t.other ? 2 : 1); i++) {
      auto a = area(t, i != 0);
      resized(i ? t.other : t.p, a.nx(), a.ny());
    }
  }
  history_ui::relayout();
  updates_ui::arrange(h);
  reveal();
  InvalidateRect(h, nullptr, FALSE);
}
const Tab *files_hit(HWND owner, POINT screen, bool activate) {
  if (!owner || owner != wnd.load() || tabs.empty() || IsIconic(owner) ||
      !ScreenToClient(owner, &screen))
    return nullptr;
  const float x = screen.x / scale, y = screen.y / scale;
  if (x < 0 || x >= W || y < 0 || y >= H)
    return nullptr;
  if (y < barHeight) {
    int i = tabAt(x, y);
    if (i < 0 || i >= int(tabs.size()) || tabs[i].viewOnly)
      return nullptr;
    if (activate && i != active) {
      active = i;
      layout(owner);
    }
    return tabs[i].focused();
  }
  const auto &page = tabs[active];
  if (page.viewOnly || onDivider(page, x, y))
    return nullptr;
  auto a=rawArea(page,paneAt(page,x,y));
  if (x>=a.x+a.w || y>=a.y+a.h) return nullptr;
  return paneAt(page, x, y) ? page.other : page.p;
}
static void add(HWND h, bool cmd) {
  auto p = create_tab(cmd, cols, rows);
  if (!p) {
    fail(L"Не удалось открыть терминал. Нужна Windows 10 x64 версии 1809 или новее с ConPTY, либо Windows 11 x64.");
    return;
  }
  tabs.push_back({p, cmd});
  active = int(tabs.size()) - 1;
  layout(h);
}
static bool confirmBusy(HWND h) {
  return MessageBox(
             h,
             L"Похоже, команда ещё выполняется. Закрыть сеанс и прервать её?",
             L"Vulporyn", MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) == IDYES;
}
static bool allowClose(HWND h, const Page &t) {
  if (!t.other && !t.host[0].muxName.empty())
    return true; // Closing this SSH client does not kill a tmux session.
  if (t.busy())
    return confirmBusy(h);
  return !t.other ||
         MessageBox(h, L"Закрыть обе области вкладки?", L"Vulporyn",
                    MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) == IDYES;
}
static void removeTab(HWND h, int i) {
  if (i < 0 || i >= int(tabs.size())) return;
  if (tabs[i].viewOnly) {
    active = i;
    layout(h);
    rejectInput(h);
    return;
  }
  if (tabs.size() == 1 && (!upload_can_close(h) || !files_can_close(h)))
    return;
  if (files_in_use(tabs[i].p) || files_in_use(tabs[i].other) || !allowClose(h, tabs[i]))
    return;
  if (tabs.size() == 1) {
    DestroyWindow(h);
    return;
  }
  auto p = tabs[i].p;
  auto q = tabs[i].other;
  tabs.erase(tabs.begin() + i);
  if (active > i || active == int(tabs.size()))
    --active;
  close_tab(p);
  if (q)
    close_tab(q);
  layout(h);
}
static Tab *splitTarget = nullptr;
static void openManager(HWND h, int mode, bool beside = false) {
  if (GetCapture() == h)
    ReleaseCapture();
  splitTarget = beside ? cur() : nullptr;
  ssh_manager(h, mode);
}
// UI thread only. Match both split panes by the same full route identity used
// by workspaces. Do not query hosts, terminals, key files or SSH configuration.
std::vector<std::wstring> ssh_live_profiles() {
  std::vector<std::wstring> ids;
  for (const auto &page : tabs) {
    for (int i = 0; i < 2; ++i) {
      auto *pane = i ? page.other : page.p;
      const auto &id = page.host[i].profileId;
      if (pane && !id.empty() && !stopped(pane))
        ids.push_back(id);
    }
  }
  return ids;
}
// Do not log endpoints from a manually typed shell or mark failed launches as recent.
static void recordCompletedProfiles() {
  for (auto &page : tabs) {
    for (int k = 0; k < (page.other ? 2 : 1); ++k) {
      auto &host = page.host[k];
      auto tab = k ? page.other : page.p;
      if (tab && !host.profileId.empty() && stopped(tab) && vp_take_clean_login(tab))
        ssh_catalog_seen(host.name.c_str(),host.address.c_str(),host.auth,host.catalogKey.c_str());
    }
  }
}
static bool checkPolicy(Remote &host, const Page *joining = nullptr) {
  if (!host.refreshPolicy()) {
    fail(L"Не удалось проверить защиту SSH-профиля. Откройте каталог заново.");
    return false;
  }
  if (host.guard && joining && (tabLockBusy(joining->p) || (joining->other && tabLockBusy(joining->other)))) {
    fail(L"Для защиты PROD завершите передачу или закройте редактор на этой вкладке.");
    return false;
  }
  return true;
}
extern "C" bool ssh_open(HWND h, const wchar_t *name, const wchar_t *address,
                         int auth, const wchar_t *key, unsigned color, bool saved) {
  if (!h || h != wnd.load() || tabs.empty() || !address || !*address)
    return false;
  if (splitTarget && (splitTarget != cur() || tabs[active].other || tabs[active].viewOnly)) {
    splitTarget = nullptr;
    fail(L"Исходная вкладка изменилась. Выберите область заново.");
    return false;
  }
  Remote host{name && *name ? name : address, address, color, auth};
  if (!*ssh_program(false)) {
    fail(L"Клиент SSH не найден или повреждён. Установите полный комплект Vulporyn с папкой OpenSSH или добавьте «Клиент OpenSSH» в дополнительных компонентах Windows.");
    return false;
  }
  host.unsaved = !saved;
  host.profileId = spaces::identity(host.name, host.address, auth, key ? key : L"");
  host.catalogKey = key ? key : L"";
  if (!checkPolicy(host,splitTarget ? &tabs[active] : nullptr)) return false;
  if (saved && auth == 2 && !host.guard) host.retrying.bind(spaces::retryToken(host.profileId));
  auto p = ssh_new(address, auth, key ? key : L"", cols, rows);
  if (!p) {
    fail(L"Не удалось запустить SSH. Проверьте адрес, путь к ключу и наличие "
         L"клиента OpenSSH для Windows.");
    return false;
  }
  if (splitTarget) {
    auto &t = tabs[active];
    t.other = p;
    t.host[1] = host;
    t.viewOnly |= host.guard;
    t.second = true;
    t.bottom = false;
    t.fraction = .5f;
    splitTarget = nullptr;
  } else {
    Page page{p, false};
    page.host[0] = host;
    page.viewOnly = host.guard;
    tabs.push_back(std::move(page));
    active = int(tabs.size()) - 1;
  }
  layout(h);
  return true;
}
#include "workspaces.inl"
#include "workspaces_ui.inl"
#include "sessions_ui.inl"
#include "search_ui.inl"
extern "C" unsigned vp_command_pid(const Tab *);
extern "C" bool vp_fix_layout(Tab *);
static command_target::Route commandRoute;
static Tab *commandPane = nullptr;
static bool ignoreCommandRepeat = false;
static RECT commandPlacement(HWND owner, int width, int height) {
  RECT pane{};
  GetClientRect(owner, &pane);
  MapWindowPoints(owner, nullptr, reinterpret_cast<POINT *>(&pane), 2);
  LONG y = pane.bottom - std::lround((ch + 10) * scale);
  if (!tabs.empty() && cur() == commandPane) {
    auto a = area(tabs[active], tabs[active].second);
    LONG x0 = pane.left, y0 = pane.top;
    pane = {x0 + std::lround(a.x * scale), y0 + std::lround(a.y * scale),
            x0 + std::lround((a.x + a.w) * scale), y0 + std::lround((a.y + a.h) * scale)};
    // Use the renderer's cursor bit only. Never infer a prompt from text.
    size_t count = 0;
    auto view = cells(cur(), &count);
    int row = a.ny() - 1;
    for (size_t i = 0; i < count; ++i)
      if (view[i].flags & 1) { row = int(i / a.nx()); break; }
    y = pane.top + std::lround((top - barHeight + row * ch) * scale);
  }
  MONITORINFO info{sizeof(info)};
  if (!GetMonitorInfoW(MonitorFromRect(&pane, MONITOR_DEFAULTTONEAREST), &info)) info.rcWork = pane;
  return command_target::place(pane, info.rcWork, y, y + std::lround(ch * scale), width,
                               height, std::lround(8 * scale));
}
static bool insertCommand(Tab *target, const std::wstring &text) {
  if (!target || target != commandPane || tabs.empty() || target != cur() ||
      tabInputLocked(target) || stopped(target) || !commands::singleLine(text, 2048) ||
      !commandRoute.matches(vp_command_pid(target)) || stopped(target)) return false;
  commandPane = nullptr; // One explicit confirmation, one paste, no Return.
  ignoreCommandRepeat = true;
  send_text(target, text.data(), text.size(), true);
  return true;
}
#include "commands_ui.inl"
namespace hint_settings {
// Cache only the existing route digest. No profile names, endpoints, history or grants.
static std::map<std::wstring, bool> mutedProfiles;
static bool saved(const Remote &host) {
  return host && !host.unsaved && host.profileId.size() == 64 &&
         host.profileId.find_first_not_of(L"0123456789abcdef") == std::wstring::npos;
}
static bool &mutedProfile(const Remote &host) {
  auto entry = mutedProfiles.try_emplace(host.profileId, false);
  if (entry.second)
    entry.first->second = sessions_ui::readFlag((L"suggest-off-" + host.profileId).c_str()) == '1';
  return entry.first->second;
}
static bool eligible() {
  if (tabs.empty() || !vp_suggest_enabled() || (!options.popular && !options.remote)) return false;
  const auto &page = tabs[active];
  const auto &host = page.remote();
  return host && !page.viewOnly && !page.suggestionsOff && !stopped(cur()) &&
         (!saved(host) || !mutedProfile(host));
}
static void load() {
  using sessions_ui::readFlag;
  vp_suggest_enable(readFlag(L"suggestions") == '1');
  options.popular = readFlag(L"suggest-popular") != '0';
  options.remote = readFlag(L"suggest-history") == '1';
  options.showCount = readFlag(L"suggest-count") == '1';
  options.popularFirst = readFlag(L"suggest-popular-first") == '1';
  const char minimum = readFlag(L"suggest-minimum");
  options.minimum = minimum == '3' || minimum == '4' ? minimum - '0' : 2;
  vp_hint_policy(options.popular, options.minimum);
}
static bool command(HWND h, int n) {
  if (n != ToggleSuggestions && n != TabSuggestions && (n < Popular || n > Mute)) return false;
  history_ui::dismiss();
  suggest_ui::reset(h);
  bool ok = true;
  auto toggle = [&](const wchar_t *key, bool &value) {
    value = !value;
    // As with the master flag, portable preferences are window-local.
    ok = portable::active() || sessions_ui::writeFlag(key, value ? '1' : '0');
  };
  switch (n) {
  case ToggleSuggestions: {
    bool on = vp_suggest_enabled();
    toggle(L"suggestions", on);
    vp_suggest_enable(on);
    break;
  }
  case TabSuggestions:
    if (!tabs.empty()) tabs[active].suggestionsOff = !tabs[active].suggestionsOff;
    break;
  case Mute:
    if (!tabs.empty() && saved(tabs[active].remote())) {
      const auto &host = tabs[active].remote();
      toggle((L"suggest-off-" + host.profileId).c_str(), mutedProfile(host));
    }
    break;
  case Popular: toggle(L"suggest-popular", options.popular); break;
  case History: toggle(L"suggest-history", options.remote); break;
  case Count: toggle(L"suggest-count", options.showCount); break;
  case Priority: toggle(L"suggest-popular-first", options.popularFirst); break;
  case Min2: case Min3: case Min4:
    options.minimum = n - Min2 + 2;
    ok = portable::active() || sessions_ui::writeFlag(L"suggest-minimum", char('0' + options.minimum));
    break;
  }
  vp_hint_policy(options.popular, options.minimum);
  if (!ok) MessageBoxW(h, L"Не удалось сохранить настройку подсказок. Она действует до закрытия окна.",
                       L"Vulporyn", MB_OK | MB_ICONWARNING);
  return true;
}
static void checkItem(HMENU m, int id, const wchar_t *label, bool checked) {
  AppendMenuW(m, MF_STRING | (checked ? MF_CHECKED : 0), id, label);
}
static void scopeMenu(HMENU m) {
  if (tabs.empty()) return;
  const auto &page = tabs[active];
  if (!page.cmd || page.remote())
    checkItem(m, TabSuggestions, L"Подсказки в этой вкладке", !page.suggestionsOff);
  if (saved(page.remote()))
    checkItem(m, Mute, L"Отключить для этого SSH-профиля", mutedProfile(page.remote()));
}
static void menu(HMENU parent) {
  HMENU m = CreatePopupMenu(), minimum = CreatePopupMenu();
  checkItem(m, ToggleSuggestions, L"Включить подсказки", vp_suggest_enabled());
  AppendMenuW(m, MF_SEPARATOR, 0, nullptr);
  checkItem(m, Popular, L"Популярные команды", options.popular);
  checkItem(m, History, L"История сервера (с разрешения)", options.remote);
  checkItem(m, Priority, L"Сначала популярные, затем история", options.popularFirst);
  for (int i = 2; i <= 4; ++i)
    AppendMenuW(minimum, MF_STRING, Min2 + i - 2, std::to_wstring(i).c_str());
  CheckMenuRadioItem(minimum, Min2, Min4, Min2 + options.minimum - 2, MF_BYCOMMAND);
  AppendMenuW(m, MF_POPUP, UINT_PTR(minimum), (L"Минимум символов: " + std::to_wstring(options.minimum)).c_str());
  checkItem(m, Count, L"Кнопка с числом вариантов", options.showCount);
  if (!tabs.empty() && (!tabs[active].cmd || tabs[active].remote())) {
    AppendMenuW(m, MF_SEPARATOR, 0, nullptr);
    scopeMenu(m);
  }
  AppendMenuW(parent, MF_POPUP, UINT_PTR(m), portable::active() ? L"Подсказки команд (до закрытия)" : L"Подсказки команд");
}
} // namespace hint_settings
#include "history_ui.inl"
static void openCommands(HWND h) {
  if (tabs.empty() || editor || !IsWindowEnabled(h) || commands_ui::showing() ||
      rejectInput(h) || stopped(cur())) return;
  highSurrogate = 0;
  commandPane = cur();
  // Capture failure still allows browsing, never insertion.
  commandRoute.capture(vp_command_pid(commandPane));
  commands_ui::open(h);
}
static bool muxAddTab(HWND owner, Tab* source, void* context, int index) {
  if (owner != wnd.load() || tabs.empty() || cur() != source || tabInputLocked(source) || stopped(source))
    return false;
  Remote remote = tabs[active].remote();
  if (!remote) {
    remote.address = vp_mux_host(context);
    remote.name = remote.address;
  }
  const std::wstring name = vp_mux_field(context,index,0);
  if (name.empty()) return false;
  if (!checkPolicy(remote)) return false;
  remote.muxName = L"tmux · " + name;
  remote.retrying.bind(L"");
  auto tab = vp_mux_join(context,index,cols,rows);
  if (!tab) return false;
  Page page{tab,false};
  page.viewOnly = remote.guard;
  page.host[0] = std::move(remote);
  tabs.push_back(std::move(page));
  active = int(tabs.size()) - 1;
  layout(owner);
  return true;
}
extern "C" void vp_log_mode(unsigned char);
static unsigned char logMode = 1;
static void setLogMode(HWND h, int cmd) {
  logMode = static_cast<unsigned char>(cmd - 50020);
  vp_log_mode(logMode);
  InvalidateRect(h, nullptr, FALSE);
  if (!(portable::active() ? portable::writeLog("0AB"[logMode])
                           : sessions_ui::writeFlag(L"log-highlight", "0AB"[logMode])))
    MessageBoxW(h,L"Не удалось сохранить режим подсветки. Он действует до закрытия окна.",L"Vulporyn",MB_OK|MB_ICONWARNING);
}
static void portableFolder(HWND h) {
  if (!IsWindowEnabled(h) || tabs.empty() || tabs[active].viewOnly) return;
  if (portable::active()) {
    if (!portable::spawn(h))
      MessageBoxW(h,L"Не удалось открыть отдельное окно.",L"Переносная папка",MB_ICONWARNING);
  } else {
    portable_ui::show(h, false);
  }
}
static void menu(HWND h) {
  auto m = CreatePopupMenu();
  keys::menuItem(m, 1, L"PowerShell", keys::Power);
  keys::menuItem(m, 2, L"CMD", keys::Cmd);
  AppendMenu(m, MF_SEPARATOR, 0, nullptr);
  AppendMenu(m, MF_STRING, 50015, portable::active() ? L"Рабочие пространства (до закрытия)…" : L"Рабочие пространства…");
  lockItem(m);
  keys::menuItem(m, 50023, L"Поиск по выводу…", keys::OutputSearch);
  keys::menuItem(m, OpenCommands, portable::active() ? L"Команды (до закрытия)…" : L"Команды…", keys::Commands);
  hint_settings::menu(m);
  if (tabs.empty() || tabs[active].viewOnly || stopped(cur()))
    EnableMenuItem(m, OpenCommands, MF_BYCOMMAND | MF_GRAYED);
  AppendMenu(m, MF_STRING, 3, L"SSH-подключение");
  keys::menuItem(m, 4, L"Быстрый поиск", keys::Palette);
  AppendMenu(m, MF_STRING, 5, L"Боковая панель");
  keys::menuItem(m, 6, L"Каталог серверов", keys::Library);
  AppendMenu(m, MF_SEPARATOR, 0, nullptr);
  keys::menuItem(m, 7, L"Горячие клавиши…", keys::Settings);
  AppendMenuW(m, MF_STRING | ((!tabs.empty() && tabs[active].viewOnly) ? MF_GRAYED : 0), 50061,
              portable::active() ? L"Открыть другую переносную папку…" : L"Переносная папка…");
  HMENU themes=CreatePopupMenu(), form=CreatePopupMenu(), transfersMenu=CreatePopupMenu();
  AppendMenu(form, MF_STRING, 50010, L"В одну строку");
  AppendMenu(form, MF_STRING, 50011, L"Широкие кнопки");
  CheckMenuRadioItem(form,50010,50011,ssh_wide_editor()?50011:50010,MF_BYCOMMAND);
  AppendMenu(themes, MF_POPUP, UINT_PTR(form), L"Форма SSH");
  HMENU logs=CreatePopupMenu();
  AppendMenu(logs, MF_STRING, 50021, L"А · Цвет текста");
  AppendMenu(logs, MF_STRING, 50022, L"Б · Акцент на сбоях");
  AppendMenu(logs, MF_STRING, 50020, L"Выключено");
  CheckMenuRadioItem(logs,0,2,logMode?logMode-1:2,MF_BYPOSITION);
  AppendMenu(themes, MF_POPUP, UINT_PTR(logs), L"Подсветка логов");
  AppendMenu(m, MF_POPUP, UINT_PTR(themes), L"Темы");
  AppendMenu(transfersMenu, MF_STRING|(files_compare()?MF_CHECKED:0), 50012, L"Сравнивать файлы по центру");
  AppendMenu(m, MF_POPUP, UINT_PTR(transfersMenu), L"Передачи");
  AppendMenuW(m, MF_STRING, updates_ui::Open, L"Обновления…");
  if (!transfers::rows.empty()) AppendMenu(m, MF_STRING, 50002, L"История передач…");
  if (!tabs.empty() && (tabs[active].remote() || manual_available(cur()))) {
    monitor_ui::menu(m);
    history_ui::menu(m);
    if (!tabs[active].viewOnly && !stopped(cur())) {
      AppendMenu(m, MF_STRING, 50016, L"Сессии tmux…");
      AppendMenu(m, MF_STRING, 50017, L"Фоновая сессия…");
    }
    keys::menuItem(m, 50001, L"Файлы сервера…", keys::Browser);
    keys::menuItem(m, 50003, L"Две панели", keys::Dual);
    if (!tabs[active].viewOnly) {
      keys::menuItem(m, 50004, L"Скопировать с сервера…", keys::QuickCopy);
      keys::menuItem(m, 50005, L"Вставить на сервер…", keys::QuickPaste);
      keys::menuItem(m, 8, L"Загрузить файлы…", keys::Upload);
      keys::menuItem(m, 9, L"Файлы из буфера…", keys::FilePaste);
    }
  }
  AppendMenu(m, MF_SEPARATOR, 0, nullptr);
  for (size_t i = 0; i < tabs.size(); i++)
    AppendMenu(m, MF_STRING | (int(i) == active ? MF_CHECKED : 0), 10 + i,
               (std::to_wstring(i + 1) + L"   " + (tabs[i].unread == 1 ? L"✓  " : tabs[i].unread ? L"!  " : L"") + tabs[i].label() +
                (i < 9 ? keys::hint(keys::Tab1 + int(i)) : L" "))
                   .c_str());
  POINT pt;
  GetCursorPos(&pt);
  Tab *origin = tabs.empty() ? nullptr : cur();
  int n = TrackPopupMenu(m, TPM_RETURNCMD, pt.x, pt.y, 0, h, nullptr);
  DestroyMenu(m);
  if (tabs.empty() || cur() != origin) return;
  if (history_ui::command(h,n)) return;
  if (monitor_ui::command(h,n)) return;
  if (n == ToggleLock) toggleLock(h);
  else if (hint_settings::command(h,n)) return;
  else if (n == 1 || n == 2)
    add(h, n == 2);
  else if (n >= 3 && n <= 6)
    openManager(h, n - 4);
  else if (n == 7)
    keys::show(h);
  else if (n == 50061) portableFolder(h);
  else if (n == updates_ui::Open) updates_ui::open(h);
  else if(n==50001) browseFiles(h);
  else if(n==50002) transfers::history();
  else if(n==50003) browseFiles(h, FileMode::Dual);
  else if(n==50004) browseFiles(h, FileMode::Pick);
  else if(n==50005) browseFiles(h, FileMode::Paste);
  else if(n==50010 || n==50011) ssh_set_wide_editor(h,n==50011);
  else if(n==50012) files_toggle_compare(h);
  else if(n>=50020 && n<=50022) setLogMode(h,n);
  else if(n==50015) showWorkspaces(h);
  else if(n==50023) output_search::open(h);
  else if(n==OpenCommands) openCommands(h);
  else if(n==50016 || n==50017) showSessions(h,n==50017);
  else if (n == 8 || n == 9)
    files::choose(h, false, n == 9);
  else if (n >= 10 && n - 10 < int(tabs.size())) {
    active = n - 10;
    layout(h);
  }
}
enum Action {
  Rename = 200,
  Duplicate,
  SideBySide,
  Stacked,
  NextPane,
  ClosePane,
  ClosePage,
  Reconnect,
  Details,
  Beside,
  SendFiles,
  SendFolders,
  SendClipboard,
  BrowseFiles = 213,
  TransferHistory = 214,
  DualFiles, QuickCopyFiles, QuickPasteFiles
};
static void finishName(HWND h, bool save) {
  if (!editor)
    return;
  HWND old = editor;
  editor = nullptr;
  if (save && editing >= 0 && editing < int(tabs.size())) {
    wchar_t b[65]{};
    GetWindowText(old, b, 65);
    std::wstring value = b;
    auto pos = value.find_first_not_of(L" \t");
    if (pos == value.npos)
      value.clear();
    else
      value = value.substr(pos, value.find_last_not_of(L" \t") - pos + 1);
    tabs[editing].name = value;
  }
  editing = -1;
  DestroyWindow(old);
  InvalidateRect(h, nullptr, FALSE);
}
static void action(HWND h, int n) {
  if (tabs.empty())
    return;
  if (GetCapture() == h)
    ReleaseCapture();
  finishName(h, true);
  auto &t = tabs[active];
  if (n == updates_ui::Open) { updates_ui::open(h); return; }
  if (n == ToggleLock) { toggleLock(h); return; }
  if (history_ui::command(h,n)) return;
  if (monitor_ui::command(h,n)) return;
  if (hint_settings::command(h,n)) return;
  if (n != NextPane && n != Rename && n != Details && n != TransferHistory &&
      n != BrowseFiles && n != DualFiles && rejectInput(h)) return;
  switch (n) {
  case 50016: case 50017: showSessions(h,n==50017);return;
  case BrowseFiles: browseFiles(h);return;
  case DualFiles: browseFiles(h, FileMode::Dual);return;
  case QuickCopyFiles: browseFiles(h, FileMode::Pick);return;
  case QuickPasteFiles: browseFiles(h, FileMode::Paste);return;
  case TransferHistory: transfers::history();return;
  case SendFiles:
  case SendFolders:
  case SendClipboard:
    files::choose(h, n == SendFolders, n == SendClipboard);
    return;
  case Beside:
    if (!t.other)
      openManager(h, -1, true);
    return;
  case Details: {
    const auto &info = t.remote();
    if (!info)
      return;
    const wchar_t *auths[] = {L"Авто", L"Пароль", L"SSH-ключ", L"SSH-агент"};
    auto message = info.address + L"\nВход: " + auths[info.auth] +
                   (vpclient::client().bundled ? L"\nКлиент: OpenSSH 10.4p1 (комплект, Preview)\n" : L"\nКлиент: Windows OpenSSH\n") +
                   (stopped(cur()) ? L"Сеанс завершён" : L"Клиент запущен");
    MessageBox(h, message.c_str(), L"SSH · Сведения о сеансе",
               MB_OK | MB_ICONINFORMATION);
    return;
  }
  case Reconnect: {
    if (!t.remote())
      return;
    auto &slot = t.second ? t.other : t.p;
    if (files_in_use(slot)) return;
    if (!stopped(slot) &&
        MessageBox(h,
                   L"Завершить текущий SSH-сеанс и открыть новый? Команды не "
                   L"будут повторены.",
                   L"Vulporyn",
                   MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) != IDYES)
      return;
    auto a = area(t, t.second);
    Remote nextHost = t.remote();
    if (!checkPolicy(nextHost,&t)) return;
    auto replacement = duplicate_tab(slot, a.nx(), a.ny());
    if (!replacement) {
      fail(L"Не удалось заново открыть SSH.");
      return;
    }
    auto prev = slot;
    slot = replacement;
    retry_ui::interrupt(h);
    highSurrogate = 0;
    t.viewOnly |= nextHost.guard;
    nextHost.freshLogin();
    t.host[t.second ? 1 : 0] = std::move(nextHost);
    close_tab(prev);
    break;
  }
  case Rename: {
    reveal();
    editing = active;
    editor = CreateWindowEx(0, L"EDIT", t.label(),
                            WS_CHILD | WS_VISIBLE | ES_AUTOHSCROLL,
                            int((56 + (active - first) * 153) * scale),
                            int(4 * scale), int(144 * scale), int(23 * scale),
                            h, nullptr, GetModuleHandle(nullptr), nullptr);
    SendMessage(editor, WM_SETFONT, (WPARAM)GetStockObject(DEFAULT_GUI_FONT),
                TRUE);
    SendMessage(editor, EM_SETLIMITTEXT, 64, 0);
    SetFocus(editor);
    SendMessage(editor, EM_SETSEL, 0, -1);
    return;
  }
  case Duplicate: {
    Remote host = t.remote();
    if (!checkPolicy(host)) return;
    auto p = duplicate_tab(cur(), cols, rows);
    if (!p) {
      fail(L"Не удалось создать копию сеанса.");
      return;
    }
    Page copy{p, t.cmd};
    copy.viewOnly = host.guard;
    copy.host[0] = std::move(host);
    copy.host[0].freshLogin();
    tabs.insert(tabs.begin() + active + 1, std::move(copy));
    ++active;
    break;
  }
  case SideBySide:
  case Stacked: {
    if (!t.other) {
      Remote host = t.remote();
      if (!checkPolicy(host,&t)) return;
      auto p = duplicate_tab(cur(), cols, rows);
      if (!p) {
        fail(L"Не удалось открыть вторую область.");
        return;
      }
      t.viewOnly |= host.guard;
      t.host[1] = std::move(host);
      t.host[1].freshLogin();
      t.other = p;
      t.second = true;
    }
    t.bottom = n == Stacked;
    t.fraction = .5f;
    break;
  }
  case NextPane:
    if (t.other)
      t.second = !t.second;
    break;
  case ClosePane:
    if (t.other) {
      if (files_in_use(cur()) || (t.remote().muxName.empty() && tab_busy(cur()) && !confirmBusy(h)))
        return;
      auto old = cur();
      if (!t.second) {
        t.p = t.other;
        t.host[0] = t.host[1];
        t.name.clear();
      }
      t.host[1] = Remote{};
      t.other = nullptr;
      t.second = false;
      close_tab(old);
    }
    break;
  case ClosePage:
    removeTab(h, active);
    return;
  default:
    return;
  }
  layout(h);
}
static void tabMenu(HWND h, int i) {
  active = i;
  layout(h);
  auto m = CreatePopupMenu();
  lockItem(m);
  if (vp_suggest_enabled()) hint_settings::scopeMenu(m);
  Tab *origin = cur();
  bool split = tabs[i].other != nullptr;
  if (!transfers::rows.empty()) AppendMenu(m, MF_STRING, TransferHistory, L"История передач…");
  if (tabs[i].remote() || manual_available(tabs[i].focused())) {
    monitor_ui::menu(m);
    history_ui::menu(m);
    if (!stopped(cur())) {
      AppendMenu(m, MF_STRING, 50016, L"Сессии tmux…");
      AppendMenu(m, MF_STRING, 50017, L"Фоновая сессия…");
      if (!tabs[i].remote().muxName.empty())
        AppendMenu(m, MF_STRING, split ? ClosePane : ClosePage, L"Отсоединиться от tmux");
    }
    keys::menuItem(m, BrowseFiles, L"Файлы сервера…", keys::Browser);
    keys::menuItem(m, DualFiles, L"Две панели", keys::Dual);
    keys::menuItem(m, QuickCopyFiles, L"Скопировать с сервера…", keys::QuickCopy);
    keys::menuItem(m, QuickPasteFiles, L"Вставить на сервер…", keys::QuickPaste);
    keys::menuItem(m, SendFiles, L"Загрузить файлы…", keys::Upload);
    AppendMenu(m, MF_STRING, SendFolders, L"Загрузить папки…");
    keys::menuItem(m, SendClipboard, L"Файлы из буфера…", keys::FilePaste);
    AppendMenu(m, MF_SEPARATOR, 0, nullptr);
  }
  if(tabs[i].remote()){
    AppendMenu(m, MF_STRING, Reconnect, tabs[i].remote().muxName.empty() ? L"Переподключить SSH" : L"Открыть обычный SSH вместо tmux");
    AppendMenu(m, MF_STRING, Details, L"Сведения о соединении");
  }
  if (!split)
    AppendMenu(m, MF_STRING, Beside, L"Открыть SSH рядом…");
  keys::menuItem(m, Rename, L"Переименовать", keys::Name);
  keys::menuItem(m, Duplicate, L"Дублировать сеанс", keys::Clone);
  AppendMenu(m, MF_SEPARATOR, 0, nullptr);
  keys::menuItem(m, SideBySide, L"Области рядом", keys::Side);
  keys::menuItem(m, Stacked, L"Одна над другой", keys::Stack);
  if (split) {
    keys::menuItem(m, NextPane, L"Другая область", keys::Toggle);
    keys::menuItem(m, ClosePane, L"Закрыть область", keys::ClosePart);
  }
  AppendMenu(m, MF_SEPARATOR, 0, nullptr);
  keys::menuItem(m, ClosePage, L"Закрыть вкладку", keys::Close);
  // The keyboard menu (Apps / Shift+F10) must reach the same modeless panel.
  AppendMenuW(m, MF_STRING, updates_ui::Open, L"Обновления…");
  if (tabs[i].viewOnly) {
    const int disabled[] = {Duplicate, SideBySide, Stacked, Reconnect, Beside, SendFiles,
                            SendFolders, SendClipboard, ClosePage, ClosePane, QuickCopyFiles,
                            QuickPasteFiles, 50016, 50017};
    for (int pos = 0; pos < GetMenuItemCount(m); ++pos)
      for (int id : disabled)
        if (GetMenuItemID(m, pos) == UINT(id)) EnableMenuItem(m, pos, MF_BYPOSITION | MF_GRAYED);
  }
  POINT pt;
  GetCursorPos(&pt);
  int n = TrackPopupMenu(m, TPM_RETURNCMD | TPM_RIGHTBUTTON, pt.x, pt.y, 0, h,
                         nullptr);
  DestroyMenu(m);
  if (n && !tabs.empty() && cur() == origin)
    action(h, n);
}
// True consumes the gesture, not necessarily a successful clipboard write.
// Ctrl+C must not interrupt the PTY if copying an existing selection failed.
static bool copyText(HWND h, bool clearOnSuccess = false) {
  auto s = selection(cur());
  if (!*s)
    return false;
  size_t n = (wcslen(s) + 1) * sizeof(wchar_t);
  auto mem = GlobalAlloc(GMEM_MOVEABLE, n);
  if (!mem)
    return true;
  auto dst = GlobalLock(mem);
  if (dst) {
    memcpy(dst, s, n);
    GlobalUnlock(mem);
    if (OpenClipboard(h)) {
      bool copied = EmptyClipboard() && SetClipboardData(CF_UNICODETEXT, mem);
      CloseClipboard();
      if (copied) {
        if (clearOnSuccess) {
          mark(cur(), -1, 0, false);
          InvalidateRect(h, nullptr, FALSE);
        }
        return true; // Windows owns mem now.
      }
    }
  }
  GlobalFree(mem);
  return true;
}
static void paste(HWND h) {
  if (rejectInput(h)) return;
  Tab *target = cur();
  if (!OpenClipboard(h))
    return;
  auto handle = GetClipboardData(CF_UNICODETEXT);
  std::wstring s;
  if (handle) {
    auto p = (const wchar_t *)GlobalLock(handle);
    if (p) {
      s.assign(p, wcsnlen(p, GlobalSize(handle) / 2));
      GlobalUnlock(handle);
    }
  }
  CloseClipboard();
  if (s.empty())
    return;
  if (s.find_first_of(L"\n\r\x1b") != s.npos &&
      MessageBox(h,
                 L"В тексте есть переносы строк или управляющие символы. "
                 L"Вставка может запустить команды. Продолжить?",
                 L"Вставка",
                 MB_ICONWARNING | MB_YESNO | MB_DEFBUTTON2) != IDYES)
    return;
  if (!tabs.empty() && target == cur()) send_text(target, s.data(), s.size(), true);
}
extern "C" bool app_cursor(const Tab*);
static void key(const wchar_t *s) { send_text(cur(), s, wcslen(s), false); }
static bool down(int k) { return (GetKeyState(k) & 0x8000) != 0; }
static const Tab *panelSession(HWND h, HWND panel) {
  if (IsWindowVisible(GetDlgItem(panel, 422)))
    return static_cast<const Tab *>(GetPropW(panel, panelTab));
  RECT r{};
  if (!GetWindowRect(panel, &r))
    return nullptr;
  return files_hit(h, {(r.left + r.right) / 2, (r.top + r.bottom) / 2}, false);
}
static bool readyList(HWND list) {
  return list && IsWindowVisible(list) && IsWindowEnabled(list);
}
static void focusFilesOrTerminal(HWND h) {
  struct Target { HWND owner, focus; } target{h, h};
  EnumThreadWindows(GetCurrentThreadId(), [](HWND panel, LPARAM data) -> BOOL {
    auto &t = *reinterpret_cast<Target *>(data);
    if (filesPanel(t.owner, panel) && IsWindowVisible(panel) && IsWindowEnabled(panel) &&
        panelSession(t.owner, panel) == cur() && readyList(GetDlgItem(panel, 402))) {
      t.focus = GetDlgItem(panel, 402);
      return FALSE;
    }
    return TRUE;
  }, reinterpret_cast<LPARAM>(&target));
  SetActiveWindow(GetAncestor(target.focus, GA_ROOT));
  SetFocus(target.focus);
}
static bool filesNavigation(HWND h, const MSG &msg) {
  if (tabs.empty() || msg.hwnd == h ||
      (msg.message != WM_KEYDOWN && msg.message != WM_SYSKEYDOWN &&
       msg.message != WM_LBUTTONDOWN))
    return false;
  HWND panel = GetAncestor(msg.hwnd, GA_ROOT);
  if (!filesPanel(h, panel) || !IsWindowVisible(panel) || !IsWindowEnabled(panel))
    return false;
  const bool click = msg.message == WM_LBUTTONDOWN;
  const int id = click ? -1 : keys::find(keys::chord(msg));
  if (!click && (id < keys::Left || id > keys::Tab9))
    return false;
  auto &page = tabs[active];
  const Tab *source = panelSession(h, panel);
  if (source && (source == page.p || source == page.other) && source != cur()) {
    history_ui::dismiss();
    suggest_ui::reset(h);
    page.second = source == page.other;
    InvalidateRect(h, nullptr, FALSE);
  }
  if (click)
    return false;
  if (GetCapture() || ((msg.lParam & (1L << 30)) && id != keys::Next && id != keys::Prev))
    return true;
  if (id >= keys::Tab1) {
    int index = id - keys::Tab1;
    if (index >= int(tabs.size()) || index == active)
      return true;
    active = index;
  } else {
    bool horizontal = id == keys::Left || id == keys::Right;
    bool forward = id == keys::Right || id == keys::Down || id == keys::Next;
    if (horizontal && IsWindowVisible(GetDlgItem(panel, 422))) {
      HWND list = GetDlgItem(panel, forward ? 422 : 402);
      if (readyList(list) && (GetDlgCtrlID(msg.hwnd) >= 421) != forward) {
        SetFocus(list);
        return true;
      }
    }
    if (id == keys::Toggle || (id <= keys::Down && page.other && page.bottom != horizontal)) {
      if (!page.other || (id != keys::Toggle && page.second == forward))
        return true;
      page.second = !page.second;
    } else {
      if ((!horizontal && id <= keys::Down) || tabs.size() == 1)
        return true;
      const int count = int(tabs.size());
      active = (active + (forward ? 1 : count - 1)) % count;
    }
  }
  layout(h);
  focusFilesOrTerminal(h);
  return true;
}
static bool editorFocused(HWND h, bool notify) {
  GUITHREADINFO ui{sizeof(ui)};
  if (tabs.empty() || editor || commands_ui::showing() || output_search::current ||
      !IsWindowEnabled(h) || !IsWindowVisible(h) || IsIconic(h) ||
      !GetGUIThreadInfo(GetCurrentThreadId(), &ui) || ui.hwndActive != h ||
      ui.hwndFocus != h || ui.hwndCapture || ui.hwndMenuOwner ||
      (ui.flags & (GUI_INMENUMODE | GUI_POPUPMENUMODE | GUI_SYSTEMMENUMODE | GUI_INMOVESIZE)) ||
      (notify ? rejectInput(h) : tabs[active].viewOnly) || tabs[active].remote() || tabs[active].cmd)
    return false;
  return true;
}
static bool singleShell(Tab *target) {
  if (!target || stopped(target) || *selection(target)) return false;
  // Only the original idle shell. Never send a fallback key to a child or PTY.
  command_target::Route route;
  return route.capture(vp_command_pid(target)) && route.processes.size() == 1 &&
         route.matches(vp_command_pid(target)) && !stopped(target);
}
static void fixLayout(HWND h) {
  if (editorFocused(h, true) && singleShell(cur())) vp_fix_layout(cur());
}
static bool shortcut(HWND h, const MSG &msg) {
  int k = int(msg.wParam), code = keys::chord(msg), id = keys::find(code);
  // Consume before releasing capture or translating a character, even on
  // refusal. Releasing Shift first must not turn a held Y into Ctrl+Y.
  static int heldFixKey = -1;
  const bool repeat = (msg.lParam & (1L << 30)) != 0;
  if (suggest_ui::keyDown(h, k, code, id, repeat)) return true;
  if (id == keys::Suggest) {
    // The managed SSH binding only opens a private editor; it never consumes
    // plain text or infers shell readiness from terminal output.
    if (hint_settings::eligible() && GetFocus()==h && GetActiveWindow()==h &&
        IsWindowEnabled(h) && !IsIconic(h) && !GetCapture() && !files::hover &&
        !editor && !commands_ui::showing() && !output_search::current && !app_cursor(cur())) {
      size_t len=0;
      const Cell *grid=cells(cur(),&len);
      bool cursor=false, selected=false;
      for (size_t i=0;grid && i<len;++i) {
        cursor |= (grid[i].flags & 1)!=0;
        selected |= (grid[i].flags & 2)!=0;
      }
      if (cursor && !selected) {
        if (!repeat) history_ui::command(h,hint_settings::Inline);
        return true;
      }
    }
    id = -1; // conditional binding: preserve normal terminal encoding
  }
  if (k == heldFixKey) {
    if (repeat) return true;
    heldFixKey = -1;
  }
  if (id == keys::FixLayout) {
    heldFixKey = k;
    if (!repeat && LOWORD(msg.lParam) <= 1) fixLayout(h);
    return true;
  }
  bool ctrl = down(VK_CONTROL);
  if (GetCapture() == h && (id >= 0 || ctrl || k == VK_ESCAPE))
    ReleaseCapture();
  if (id == keys::CopySel) {
    // A conditional binding must fall through to normal terminal encoding
    // (including function keys), not just TranslateMessage for Ctrl+C.
    if ((msg.lParam & (1L << 30)) || copyText(h, true) || rejectInput(h))
      return true;
    id = -1;
  }
  if (id >= 0 && (id < keys::NewProfile || id >= keys::Upload)) {
    if ((msg.lParam & (1L << 30)) && id != keys::PgUp && id != keys::PgDown &&
        id != keys::Next && id != keys::Prev)
      return true;
    if (id >= keys::Tab1 && id <= keys::Tab9) {
      int i = id - keys::Tab1;
      if (i < int(tabs.size()) && i != active) {
        active = i;
        layout(h);
      }
      return true;
    }
    if (id <= keys::Down) {
      auto &p = tabs[active];
      bool vertical = id == keys::Up || id == keys::Down;
      if (p.other && vertical == p.bottom) {
        bool second = id == keys::Right || id == keys::Down;
        if (p.second != second)
          action(h, NextPane);
      }
      return true;
    }
    switch (id) {
    case keys::Next:
    case keys::Prev:
      active = (active + (id == keys::Prev ? int(tabs.size()) - 1 : 1)) %
               int(tabs.size());
      layout(h);
      break;
    case keys::Toggle:
      action(h, NextPane);
      break;
    case keys::Power:
    case keys::Cmd:
      add(h, id == keys::Cmd);
      break;
    case keys::Name:
      action(h, Rename);
      break;
    case keys::Clone:
      action(h, Duplicate);
      break;
    case keys::Side:
      action(h, SideBySide);
      break;
    case keys::Stack:
      action(h, Stacked);
      break;
    case keys::ClosePart:
      action(h, ClosePane);
      break;
    case keys::Close:
      removeTab(h, active);
      break;
    case keys::Palette:
    case keys::Library:
      openManager(h, id == keys::Palette ? 0 : 2);
      break;
    case keys::Copy:
      copyText(h);
      break;
    case keys::Paste:
    case keys::Paste2:
    case keys::Paste3:
      paste(h);
      break;
    case keys::PgUp:
    case keys::PgDown:
      wheel(cur(), (id == keys::PgUp ? 1 : -1) * (rows - 1));
      InvalidateRect(h, nullptr, FALSE);
      break;
    case keys::Settings:
      keys::show(h);
      break;
    case keys::OutputSearch: output_search::open(h);return true;
    case keys::Commands: openCommands(h);return true;
    case keys::Browser: browseFiles(h);return true;
    case keys::Dual: browseFiles(h,FileMode::Dual);return true;
    case keys::QuickCopy: browseFiles(h,FileMode::Pick);return true;
    case keys::QuickPaste: browseFiles(h,FileMode::Paste);return true;
    case keys::Upload:
    case keys::FilePaste:
      if (!rejectInput(h)) files::choose(h, false, id == keys::FilePaste);
      break;
    }
    return true;
  }
  // Windows routes bare F10 as a system key. Preserve Alt+F10 and menu chords.
  if (down(VK_MENU) || (msg.message == WM_SYSKEYDOWN &&
                        (k != VK_F10 || (msg.lParam & (1L << 29)))))
    return false;
  if (k == VK_APPS || (k == VK_F10 && down(VK_SHIFT) && !ctrl)) {
    if (!(msg.lParam & (1L << 30))) tabMenu(h, active);
    return true;
  }
  if (tabs[active].viewOnly) {
    if (k != VK_SHIFT && k != VK_CONTROL) rejectInput(h);
    return true; // before TranslateMessage: no queued characters on unlock
  }
  if (k >= VK_F1 && k <= VK_F12 && !ctrl && !down(VK_SHIFT)) {
    static const wchar_t* const f[] = {L"\033OP",L"\033OQ",L"\033OR",L"\033OS",
      L"\033[15~",L"\033[17~",L"\033[18~",L"\033[19~",L"\033[20~",L"\033[21~",L"\033[23~",L"\033[24~"};
    key(f[k-VK_F1]);
    return true;
  }
  switch (k) {
  case VK_UP:
  case VK_DOWN:
  case VK_RIGHT:
  case VK_LEFT:
  case VK_HOME:
  case VK_END: {
    // VK_END, VK_HOME, VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN are consecutive.
    const wchar_t last = L"FHDACB"[k-VK_END];
    const int modifier = 1 + (down(VK_SHIFT)?1:0) + (ctrl?4:0);
    wchar_t seq[] = L"\033[1;0A";
    if(modifier==1){seq[1]=app_cursor(cur())?L'O':L'[';seq[2]=last;seq[3]=0;}
    else {seq[4]=wchar_t(L'0'+modifier);seq[5]=last;}
    key(seq);
    break;
  }
  case VK_DELETE:
    key(L"\033[3~");
    break;
  case VK_INSERT:
    key(L"\033[2~");
    break;
  case VK_PRIOR:
    key(L"\033[5~");
    break;
  case VK_NEXT:
    key(L"\033[6~");
    break;
  default:
    return false;
  }
  return true;
}
#include "retry_ui.inl"
static LRESULT CALLBACK proc(HWND h, UINT m, WPARAM w, LPARAM l) {
  float x = GET_X_LPARAM(l) / scale, y = GET_Y_LPARAM(l) / scale;
  if (history_ui::box) {
    if (m == WM_CHAR || m == WM_PASTE) return 0;
    if (m == WM_LBUTTONDOWN || m == WM_RBUTTONDOWN || m == WM_MBUTTONDOWN ||
        m == WM_CLOSE || m == WM_DESTROY || (m == WM_COMMAND && !l && w != history_ui::Open && w != hint_settings::Inline))
      history_ui::dismiss();
  }
  switch (m) {
  case WM_KILLFOCUS:
  case WM_ENTERMENULOOP:
  case WM_ENTERSIZEMOVE:
    if (m != WM_KILLFOCUS && retry_ui::seconds) retry_ui::interrupt(h);
    [[fallthrough]];
  case WM_PASTE:
  case WM_DROPFILES:
  case WM_COMMAND:
  case WM_LBUTTONDBLCLK:
  case WM_MBUTTONUP:
  case WM_RBUTTONUP:
  case WM_CLOSE:
  case WM_DESTROY:
    suggest_ui::reset(h);
    break;
  }
  switch (m) {
  case WM_NCCALCSIZE:
    // At creation Windows passes a RECT, not NCCALCSIZE_PARAMS. Keep the
    // entire proposed client area in both cases, including the first frame.
    if (w && IsZoomed(h)) {
      auto r = &((NCCALCSIZE_PARAMS *)l)->rgrc[0];
      MONITORINFO info{sizeof(MONITORINFO)};
      GetMonitorInfo(MonitorFromWindow(h, MONITOR_DEFAULTTONEAREST), &info);
      *r = info.rcWork;
    }
    return 0;
  case WM_NCHITTEST: {
    POINT p = {GET_X_LPARAM(l), GET_Y_LPARAM(l)};
    ScreenToClient(h, &p);
    x = p.x / scale;
    y = p.y / scale;
    if (!IsZoomed(h)) {
      if (y < 5)
        return x < 7 ? HTTOPLEFT : x > W - 7 ? HTTOPRIGHT : HTTOP;
      if (y > H - 6)
        return x < 7 ? HTBOTTOMLEFT : x > W - 7 ? HTBOTTOMRIGHT : HTBOTTOM;
      if (x < 5)
        return HTLEFT;
      if (x > W - 5)
        return HTRIGHT;
    }
    if (y < barHeight && x > plusX() + 54 && x < W - 132)
      return HTCAPTION;
    return HTCLIENT;
  }
  case WM_GETMINMAXINFO:
    ((MINMAXINFO *)l)->ptMinTrackSize = {LONG(440 * scale), LONG(210 * scale)};
    return 0;
  case WM_DPICHANGED: {
    scale = HIWORD(w) / 96.f;
    reset();
    RECT r = *(RECT *)l;
    SetWindowPos(h, nullptr, r.left, r.top, r.right - r.left, r.bottom - r.top,
                 SWP_NOZORDER | SWP_NOACTIVATE);
    layout(h);
    return 0;
  }
  case WM_MOVE:
    if (IsWindowVisible(transfers::hub)) transfers::update();
    files_sync(h);
    return 0;
  case WM_APP + 79:
    if (!IsIconic(h))
      layout(h);
    return 0;
  case WM_POWERBROADCAST:
    if (w == PBT_APMSUSPEND) retry_ui::interrupt(h);
    if (w == PBT_APMRESUMEAUTOMATIC) retry_ui::sync(h,false);
    return TRUE;
  case WM_ACTIVATE:
    if (LOWORD(w) == WA_INACTIVE && retry_ui::seconds) retry_ui::interrupt(h);
    if (LOWORD(w) != WA_INACTIVE && !tabs.empty()) retry_ui::sync(h,false);
    break;
  case WM_SIZE:
    if (w == SIZE_MINIMIZED) retry_ui::interrupt(h);
    if (w != SIZE_MINIMIZED) {
      if (rt)
        check(rt->Resize(SizeU(LOWORD(l), HIWORD(l))));
      layout(h);
    }
    return 0;
  case WM_ERASEBKGND:
    return 1;
  case WM_PAINT: {
    PAINTSTRUCT ps;
    BeginPaint(h, &ps);
    if (!IsIconic(h))
      draw(h);
    EndPaint(h, &ps);
    return 0;
  }
  case Wake:
    pending = false;
    completion::receive(h);
    recordCompletedProfiles();
    retry_ui::sync(h,false);
    if (!scheduled) {
      scheduled = true;
      SetTimer(h, 1, 16, nullptr);
      InvalidateRect(h, nullptr, FALSE);
    } else
      dirty = true;
    return 0;
  case WM_TIMER:
    if (updates_ui::timer(h, w)) return 0;
    if (w == monitor_ui::Timer) { monitor_ui::tick(h); return 0; }
    if (w == retry_ui::Timer) { retry_ui::sync(h,true); return 0; }
    if (w == completion::Timer) {
      if (GetTickCount64() >= completion::until) completion::hide(h);
      return 0;
    }
    if (w == LockTimer) {
      KillTimer(h, LockTimer);
      InvalidateRect(h, nullptr, FALSE);
      return 0;
    }
    if (w == 1) {
      if (dirty) {
        dirty = false;
        InvalidateRect(h, nullptr, FALSE);
      } else {
        KillTimer(h, 1);
        scheduled = false;
      }
    }
    return 0;
  case WM_DROPFILES:
    files::legacy(h, reinterpret_cast<HDROP>(w));
    return 0;
  case WM_DRAWITEM:
    if (l && retry_ui::draw(*reinterpret_cast<DRAWITEMSTRUCT *>(l))) return TRUE;
    if (l && completion::draw(*reinterpret_cast<DRAWITEMSTRUCT *>(l))) return TRUE;
    break;
  case WM_COMMAND:
    if (l && HIWORD(w) == BN_CLICKED && retry_ui::click(h, HWND(l), LOWORD(w))) return 0;
    if (!l && commands_ui::showing() && w != ToggleLock) return 0;
    if (!l && w == OpenCommands) { openCommands(h); return 0; }
    if (l && HIWORD(w) == BN_CLICKED &&
        (HWND(l) == completion::jump || HWND(l) == completion::dismiss)) {
      int i = completion::target();
      if (HWND(l) == completion::jump && i >= 0 && IsWindowEnabled(h) &&
          GetTickCount64() < completion::until) {
        active = i;
        tabs[i].second = tabs[i].toastSecond && tabs[i].other;
      }
      completion::hide(h);
      layout(h);
      SetFocus(h);
      return 0;
    }
    if (!l && w==50023) { output_search::open(h);return 0; }
    if (!l && output_search::current) return 0;
    if (!l && w == updates_ui::Open) { updates_ui::open(h); return 0; }
    if (!l && w==50061) { portableFolder(h);return 0; }
    if (!l && history_ui::command(h,int(w))) return 0;
    if (!l && monitor_ui::command(h,int(w))) return 0;
    if (!l && w == ToggleLock) { toggleLock(h); return 0; }
    if (!l && hint_settings::command(h,int(w))) return 0;
    if (!l && w>=50020 && w<=50022) {
      setLogMode(h,int(w));return 0;
    }
    if (!l && (w == 50016 || w == 50017)) {
      if (!tabs.empty()) showSessions(h,w==50017);
      return 0;
    }
    if (!l && w == 50015) {
      showWorkspaces(h);
      return 0;
    }
    if (!l && (w==50010 || w==50011 || w==50012)) {
      if(w==50012) files_toggle_compare(h); else ssh_set_wide_editor(h,w==50011);
      return 0;
    }
    if (!l && w == 310) {
      keys::show(h);
      return 0;
    }
    if (editor && HWND(l) == editor && HIWORD(w) == EN_KILLFOCUS) {
      finishName(h, true);
      return 0;
    }
    if (l == 0 && w >= 300 && w <= 303) {
      openManager(h, int(w) - 301);
      return 0;
    }
    if (l == 0 && LOWORD(w) >= Rename && LOWORD(w) <= QuickPasteFiles)
      action(h, LOWORD(w));
    return 0;
  case WM_CTLCOLOREDIT: {
    static HBRUSH editBackground = CreateSolidBrush(RGB(32, 42, 59));
    SetTextColor(HDC(w), RGB(220, 227, 242));
    SetBkColor(HDC(w), RGB(32, 42, 59));
    return LRESULT(editBackground);
  }
  case WM_MBUTTONUP: {
    int i = tabAt(x, y);
    if (i >= 0) {
      SetFocus(h);
      removeTab(h, i);
    }
    return 0;
  }
  case WM_LBUTTONDBLCLK: {
    int i = tabAt(x, y);
    if (i >= 0 && x - 54 - (i - first) * 153 <= 117) {
      if (i != active) {
        active = i;
        layout(h);
      }
      action(h, Rename);
      return 0;
    }
  }
    [[fallthrough]];
  case WM_LBUTTONDOWN: {
    if (suggest_ui::pointer(h, x, y, 0)) return 0;
    suggest_ui::reset(h);
    SetFocus(h);
    if (y < barHeight) {
      if (x > W - 44)
        SendMessage(h, WM_CLOSE, 0, 0);
      else if (x > W - 88)
        ShowWindow(h, IsZoomed(h) ? SW_RESTORE : SW_MAXIMIZE);
      else if (x > W - 132)
        ShowWindow(h, SW_MINIMIZE);
      else if (x < 54 || x >= plusX() + 26)
        menu(h);
      else if (x >= plusX())
        add(h, false);
      else {
        int i = int((x - 54) / 153);
        if (x - 54 - i * 153 > 117)
          removeTab(h, i + first);
        else {
          active = i + first;
          moving = true;
          SetCapture(h);
          layout(h);
        }
      }
      return 0;
    }
    if (!tabs.empty()) {
      auto &t = tabs[active];
      if (onDivider(t, x, y)) {
        dividing = true;
        SetCapture(h);
        return 0;
      }
      t.second = paneAt(t, x, y);
      retry_ui::sync(h,false);
      auto pane = area(t, t.second);
      x -= pane.x;
      y -= pane.y - barHeight;
      int cols = pane.nx(), rows = pane.ny();
      drag = true;
      moved = false;
      anchorX = std::clamp(int((x - left) / cw), 0, cols - 1);
      anchorY = std::clamp(int((y - top) / ch), 0, rows - 1);
      SetCapture(h);
      mark(cur(), -1, 0, false);
      InvalidateRect(h, nullptr, FALSE);
    }
    return 0;
  }
  case WM_SETCURSOR:
    if (!tabs.empty() && LOWORD(l) == HTCLIENT) {
      POINT pt;
      GetCursorPos(&pt);
      ScreenToClient(h, &pt);
      auto &t = tabs[active];
      if (onDivider(t, pt.x / scale, pt.y / scale)) {
        SetCursor(LoadCursor(nullptr, t.bottom ? IDC_SIZENS : IDC_SIZEWE));
        return TRUE;
      }
    }
    break;
  case WM_MOUSEMOVE:
    if (moving) {
      int i = tabAt(x, y);
      if (i >= 0 && i != active) {
        auto tab = std::move(tabs[active]);
        tabs.erase(tabs.begin() + active);
        tabs.insert(tabs.begin() + i, std::move(tab));
        active = i;
        InvalidateRect(h, nullptr, FALSE);
      }
      return 0;
    }
    if (dividing) {
      auto &t = tabs[active];
      t.fraction = t.bottom ? (y - barHeight) / std::max(1.f, pageBottom(t) - barHeight) : x / W;
      layout(h);
      return 0;
    }
    if (drag) {
      auto &t = tabs[active];
      auto pane = area(t, t.second);
      x -= pane.x;
      y -= pane.y - barHeight;
      int cols = pane.nx(), rows = pane.ny();
      if (!moved) {
        if (int((x - left) / cw) == anchorX && int((y - top) / ch) == anchorY)
          return 0;
        mark(cur(), anchorX, anchorY, false);
        moved = true;
      }
      mark(cur(), std::clamp(int((x - left) / cw), 0, cols - 1),
           std::clamp(int((y - top) / ch), 0, rows - 1), true);
      InvalidateRect(h, nullptr, FALSE);
    }
    return 0;
  case WM_CAPTURECHANGED:
    moving = dividing = drag = false;
    InvalidateRect(h, nullptr, FALSE);
    return 0;
  case WM_LBUTTONUP:
    if (GetCapture() == h)
      ReleaseCapture();
    return 0;
  case WM_MOUSEWHEEL:
    if (!tabs.empty()) {
      POINT pt = {GET_X_LPARAM(l), GET_Y_LPARAM(l)};
      if (monitor_ui::wheelAt(pt,GET_WHEEL_DELTA_WPARAM(w))) return 0;
      ScreenToClient(h, &pt);
      const int delta = GET_WHEEL_DELTA_WPARAM(w);
      if (delta && suggest_ui::pointer(h, pt.x / scale, pt.y / scale, delta)) return 0;
      suggest_ui::reset(h);
      auto &t = tabs[active];
      wheel(paneAt(t, pt.x / scale, pt.y / scale) ? t.other : t.p,
            delta * 3 / 120);
      InvalidateRect(h, nullptr, FALSE);
    }
    return 0;
  case WM_RBUTTONUP: {
    SetFocus(h);
    int i = tabAt(x, y);
    if (i >= 0)
      tabMenu(h, i);
    else if (y < barHeight)
      menu(h);
    else if (!tabs.empty() && !onDivider(tabs[active], x, y)) {
      auto &t = tabs[active];
      t.second = paneAt(t, x, y);
      retry_ui::sync(h,false);
      InvalidateRect(h, nullptr, FALSE);
      auto target=cur();
      if (!(w & MK_SHIFT) && !down(VK_SHIFT) && copyText(h, true)) {
        return 0;
      }
      HMENU popup=CreatePopupMenu();
      AppendMenuW(popup,MF_STRING|(*selection(target)?0:MF_GRAYED),1,L"Копировать");
      keys::menuItem(popup,2,L"Вставить",keys::Paste);
      if (t.viewOnly) EnableMenuItem(popup, 2, MF_BYCOMMAND | MF_GRAYED);
      if(t.remote() || manual_available(target)){
        AppendMenuW(popup,MF_SEPARATOR,0,nullptr);
        keys::menuItem(popup,3,L"Файлы сервера…",keys::Browser);
        keys::menuItem(popup,4,L"Две панели",keys::Dual);
        if (!t.viewOnly) {
          keys::menuItem(popup,5,L"Скопировать с сервера…",keys::QuickCopy);
          keys::menuItem(popup,6,L"Вставить на сервер…",keys::QuickPaste);
        }
      }
      POINT pt{GET_X_LPARAM(l),GET_Y_LPARAM(l)};ClientToScreen(h,&pt);
      int n=TrackPopupMenu(popup,TPM_RETURNCMD|TPM_RIGHTBUTTON,pt.x,pt.y,0,h,nullptr);
      DestroyMenu(popup);
      if(tabs.empty() || target!=cur())return 0;
      if(n==1)copyText(h);
      else if(n==2)paste(h);
      else if(n==3)browseFiles(h);
      else if(n==4)browseFiles(h,FileMode::Dual);
      else if(n==5)browseFiles(h,FileMode::Pick);
      else if(n==6)browseFiles(h,FileMode::Paste);
    }
    return 0;
  }
  case WM_CHAR:
    if (commands_ui::showing()) return 0;
    if (!w) suggest_ui::reset(h);
    if (!tabs.empty() && w) {
      if (rejectInput(h)) return 0;
      auto &high = highSurrogate;
      wchar_t c = wchar_t(w);
      if (IS_HIGH_SURROGATE(c)) {
        suggest_ui::reset(h);
        high = c;
        return 0;
      }
      wchar_t pair[2] = {high, c};
      bool two = high && IS_LOW_SURROGATE(c);
      high = 0;
      send_text(cur(), two ? pair : &c, two ? 2 : 1, false);
      suggest_ui::typed(h, unsigned(c));
    }
    return 0;
  case WM_CLOSE:
    retry_ui::interrupt(h);
    if (commands_ui::showing()) { commands_ui::dismiss(); return 0; }
    if (!upload_can_close(h) || !files_can_close(h))
      return 0;
    if (tabs.size() == 1) {
      if (tabs.front().viewOnly ?
          MessageBoxW(h, L"Закрыть Vulporyn и завершить защищённый сеанс?", L"Vulporyn",
                      MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) == IDYES : allowClose(h, tabs.front()))
        DestroyWindow(h);
      return 0;
    }
    if (std::any_of(tabs.begin(), tabs.end(),
                    [](auto &t) { return t.busy(); })) {
      if (MessageBox(h,
                     L"Похоже, команда ещё выполняется. Закрыть все вкладки и "
                     L"прервать работу?",
                     L"Vulporyn",
                     MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) == IDYES)
        DestroyWindow(h);
      return 0;
    }
    if (tabs.empty() ||
        MessageBox(h, L"Закрыть все вкладки и завершить локальные сеансы?",
                   L"Vulporyn",
                   MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) == IDYES)
      DestroyWindow(h);
    return 0;
  case WM_DESTROY:
    updates_ui::stop(h);
    KillTimer(h,monitor_ui::Timer);
    monitor_ui::panes.clear();
    retry_ui::interrupt(h);
    files::detach(h);
    wnd = nullptr;
    PostQuitMessage(0);
    return 0;
  }
  return DefWindowProc(h, m, w, l);
}
extern "C" int window_main(bool cmd, bool openingPortable) {
  SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
  scale = GetDpiForSystem() / 96.f;
  if (openingPortable) {
    // Restrictive marker only. Also inherited by OpenSSH's separate askpass
    // helpers, which otherwise could look up a matching local password.
    if (!SetEnvironmentVariableW(L"VULPORYN_NO_CREDENTIAL_STORE",L"1")) return 5;
    const auto hr=OleInitialize(nullptr);
    if (FAILED(hr)) return 5;
    const bool ready=portable_ui::show(nullptr,true) && portable::active();
    OleUninitialize();
    if (!ready) return 0; // Cancel is not a request for the local profile.
  }
  check(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED,
                          factory.GetAddressOf()));
  check(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED,
                            __uuidof(IDWriteFactory),
                            (IUnknown **)dw.GetAddressOf()));
  auto fmt = [](auto &f, const wchar_t *name, float size, bool strong) {
    check(dw->CreateTextFormat(name, nullptr,
                               strong ? DWRITE_FONT_WEIGHT_BOLD
                                      : DWRITE_FONT_WEIGHT_NORMAL,
                               DWRITE_FONT_STYLE_NORMAL,
                               DWRITE_FONT_STRETCH_NORMAL, size, L"ru-ru", &f));
    f->SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
  };
  fmt(mono, L"Consolas", 17, false);
  fmt(bold, L"Consolas", 17, true);
  fmt(ui, L"Segoe UI", 14, false);
  fmt(symbol, L"Segoe MDL2 Assets", 14, false);
  WNDCLASS wc{};
  wc.style = CS_DBLCLKS;
  wc.hInstance = GetModuleHandle(nullptr);
  wc.lpfnWndProc = proc;
  wc.lpszClassName = L"VulporynWindow";
  wc.hCursor = LoadCursor(nullptr, IDC_ARROW);
  wc.hIcon = LoadIcon(wc.hInstance, MAKEINTRESOURCE(1));
  if (!RegisterClass(&wc))
    return 2;
  HWND h =
      CreateWindow(wc.lpszClassName, openingPortable ? L"Vulporyn · Переносная папка" : L"Vulporyn", WS_OVERLAPPEDWINDOW | WS_CLIPCHILDREN,
                   CW_USEDEFAULT, CW_USEDEFAULT, int(1024 * scale),
                   int(650 * scale), nullptr, nullptr, wc.hInstance, nullptr);
  if (!h)
    return 3;
  wnd = h;
  BOOL yes = TRUE;
  DwmSetWindowAttribute(h, 20, &yes, sizeof yes);
  hint_settings::load();
  layout(h);
  add(h, cmd);
  if (tabs.empty())
    return 4;
  auto ole = OleInitialize(nullptr);
  files::attach(h);
  const char savedLogMode=portable::active() ? portable::readLog() : sessions_ui::readFlag(L"log-highlight");
  logMode=savedLogMode=='0'?0:savedLogMode=='B'?2:1;
  vp_log_mode(logMode);
  ShowWindow(h, SW_SHOW);
  UpdateWindow(h);
  keys::load();
  updates_ui::start(h);
  MSG msg{};
  BOOL received;
  while ((received = GetMessage(&msg, nullptr, 0, 0)) > 0) {
    if (updates_ui::filter(h,msg)) continue;
    if (history_ui::filter(h,msg)) continue;
    if (msg.hwnd == h && msg.message == WM_KEYDOWN && msg.wParam == VK_ESCAPE && retry_ui::escape(h)) {
      continue;
    }
    if (commands_ui::filter(msg)) continue;
    if (msg.hwnd == h && (msg.message == WM_KEYDOWN || msg.message == WM_SYSKEYDOWN)) {
      if (commands_ui::showing()) continue;
      if (ignoreCommandRepeat && (msg.lParam & (1L << 30)) &&
          (msg.wParam == VK_RETURN || msg.wParam == VK_SPACE)) continue;
      ignoreCommandRepeat = false;
    }
    if (output_search::filter(msg) || sessionsFilter(&msg) || filesNavigation(h, msg) || files_filter(&msg) || upload_filter(&msg) ||
        keys::filter(msg) || ssh_filter(&msg))
      continue;
    if (editor && msg.hwnd == editor && msg.message == WM_KEYDOWN &&
        (msg.wParam == VK_RETURN || msg.wParam == VK_ESCAPE)) {
      finishName(h, msg.wParam == VK_RETURN);
      SetFocus(h);
      continue;
    }
    if (msg.hwnd == h && msg.message == WM_SYSKEYUP && msg.wParam == VK_F10 &&
        !(msg.lParam & (1L << 29)) && !down(VK_MENU))
      continue;
    if (msg.hwnd == h &&
        (msg.message == WM_KEYDOWN || msg.message == WM_SYSKEYDOWN) &&
        !tabs.empty() && shortcut(h, msg))
      continue;
    TranslateMessage(&msg);
    DispatchMessage(&msg);
  }
  // Neither GetMessage failure nor a premature WM_QUIT authorizes installation.
  updates_ui::finish(received == 0 && msg.wParam == 0 && !IsWindow(h));
  if (SUCCEEDED(ole))
    OleUninitialize();
  for (auto &t : tabs) {
    close_tab(t.p);
    if (t.other)
      close_tab(t.other);
  }
  return 0;
}
