// Included in window.cpp after action(). The timer owns no Tab or Page pointer.
namespace retry_ui {
constexpr UINT_PTR Timer = 4355;
constexpr UINT Cancel = 4356, Manual = 4357, Hide = 4358, Approve = 4359;
static Tab *shown = nullptr; // equality only; never dereferenced
static HWND primary = nullptr, dismiss = nullptr;
static bool asking = false;
static unsigned seconds = 0;
static bool available(HWND h, const Page &page, Tab *tab) {
  return !page.viewOnly && page.focused() == tab && IsWindowVisible(h) && !IsIconic(h) && GetActiveWindow() == h &&
         IsWindowEnabled(h) && !editor && !commands_ui::showing() && !output_search::current &&
         !tabLockBusy(tab) && !GetCapture() && !moving && !dividing && !drag;
}
static void clear(HWND h) {
  KillTimer(h, Timer);
  shown = nullptr;
  asking = false;
  seconds = 0;
  HWND a = primary, b = dismiss;
  primary = dismiss = nullptr;
  if (a) DestroyWindow(a);
  if (b) DestroyWindow(b);
  if (a || b) InvalidateRect(h, nullptr, FALSE);
}
static void interrupt(HWND h) {
  for (auto &page : tabs)
    for (auto &host : page.host)
      if (host.retrying.counting()) host.retrying.cancel();
  clear(h);
}
static bool paint(const Remote &host, Tab *tab, const Area &a, bool warning) {
  if (shown != tab || !primary) return false;
  const float edge = a.x + a.w, base = a.y + a.h;
  if (host.retrying.counting()) {
    float width = std::min(a.w - 20, 283.f), x = edge - width - 10, y = base - 86;
    box(x, y, width, 76, 0x40516b, 5);
    box(x+1, y+1, width-2, 74, 0x1b2435, 5);
    auto title = L"Связь потеряна · " + host.name;
    text(x+12, y+7, title.c_str(), 0xe7eef8, ui.Get(), width-24);
    auto tick = L"Вход через " + std::to_wstring(seconds) + L" с";
    text(x+12, y+39, tick.c_str(), jade, ui.Get(), width-118);
    box(x+3, base-12, (width-6)*seconds/10.f, 2, jade);
  } else {
    box(a.x, base-36, a.w, 36, 0x1a2131);
    auto title = asking ? L"Новый вход · " + host.address
                         : warning ? std::wstring(L"Проверьте отпечаток сервера и права на ключ")
                                   : L"SSH завершён · " + host.name;
    text(a.x+10, base-29, title.c_str(), amber, ui.Get(), a.w-211);
  }
  return true;
}
static bool draw(const DRAWITEMSTRUCT &item) {
  if (!primary || (item.hwndItem != primary && item.hwndItem != dismiss)) return false;
  HDC dc = item.hDC;
  int saved = SaveDC(dc);
  RECT r = item.rcItem;
  SelectObject(dc, GetStockObject(DC_BRUSH));
  SelectObject(dc, GetStockObject(DC_PEN));
  SetDCBrushColor(dc, RGB(27,36,53));
  FillRect(dc, &r, HBRUSH(GetStockObject(DC_BRUSH)));
  SetDCBrushColor(dc, (item.itemState & ODS_SELECTED) ? RGB(45,69,82) : RGB(34,47,65));
  SetDCPenColor(dc, RGB(68,87,114));
  RoundRect(dc,0,0,r.right,r.bottom,8,8);
  SetBkMode(dc, TRANSPARENT);
  auto font = CreateFontW(-int(13*scale),0,0,0,FW_NORMAL,FALSE,FALSE,FALSE,
                          DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");
  SelectObject(dc, font);
  SetTextColor(dc, item.CtlID == Manual || item.CtlID == Approve ? RGB(92,222,178) : RGB(234,241,252));
  wchar_t label[64]{};
  GetWindowTextW(item.hwndItem,label,64);
  DrawTextW(dc,label,-1,&r,DT_CENTER|DT_SINGLELINE|DT_VCENTER|DT_NOPREFIX);
  RestoreDC(dc,saved);
  DeleteObject(font);
  return true;
}
static HWND button(HWND h, UINT id, const wchar_t *title) {
  return CreateWindowW(L"BUTTON", title, WS_CHILD | BS_OWNERDRAW, 0,0,0,0,h,
                       HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
}
static void place(HWND b, float x, float y, float width) {
  SetWindowPos(b, HWND_TOP, int(x*scale), int(y*scale), int(width*scale), int(25*scale),
               SWP_NOACTIVATE | SWP_SHOWWINDOW);
}
static void sync(HWND h, bool timer) {
  if (tabs.empty()) return clear(h);
  // Do not defer a hidden loss until a later tab activation.
  for (auto &p : tabs) {
    for (int k = 0; k < (p.other ? 2 : 1); ++k) {
      auto &other = p.host[k].retrying;
      auto tab = k ? p.other : p.p;
      if (other.watching() && tab && tab != cur() && stopped(tab)) other.cancel();
    }
  }
  auto &page = tabs[active];
  auto &slot = page.second ? page.other : page.p;
  auto &host = page.host[page.second ? 1 : 0];
  if (shown && shown != slot) interrupt(h);
  if (!slot || !host || !stopped(slot) || !host.muxName.empty()) {
    if (shown) clear(h);
    return;
  }
  auto &state = host.retrying;
  auto a = area(page,page.second);
  bool safe = available(h,page,slot) && a.w >= 268 && a.h >= 96 &&
              !transfers::active && !transfers::pending && !IsWindowVisible(transfers::hub);
  auto now = GetTickCount64();
  if (state.watching()) {
    const bool lost = vp_ssh_loss(slot);
    auto grant = safe && lost ? spaces::retryToken(host.profileId) : L"";
    now = GetTickCount64();
    if (state.arm(grant,lost,safe,now)) {
      primary = button(h,Cancel,L"Отменить");
      if (!primary || !SetTimer(h,Timer,200,nullptr)) {
        state.cancel();
        clear(h);
      }
    }
  }
  if (state.counting()) {
    if (!safe || !primary || (timer && !IsWindowVisible(primary))) {
      state.cancel();
      clear(h);
    } else if (timer && !state.left(now)) {
      const auto grant = spaces::retryToken(host.profileId);
      const bool approved = host.refreshPolicy() && !host.guard;
      const bool attempt = state.take(GetTickCount64(),approved && available(h,page,slot) && vp_ssh_loss(slot),grant);
      clear(h);
      if (attempt) {
        highSurrogate = 0;
        suggest_ui::reset(h);
        if (auto fresh = vp_ssh_retry(slot,a.nx(),a.ny())) {
          auto old = slot;
          slot = fresh;
          close_tab(old);
          layout(h);
          return;
        }
      }
    }
  }
  if (page.viewOnly || host.hidden || a.w < 242 || a.h < 40 || IsIconic(h)) {
    if (shown) clear(h);
    return;
  }
  float edge = a.x + a.w, base = a.y + a.h;
  if (state.counting()) {
    auto left = state.left(now);
    if (left != seconds || !shown) {
      seconds = left;
      InvalidateRect(h,nullptr,FALSE);
    }
    if (!timer || !shown) place(primary,edge-112,base-49,90);
  } else {
    if (!primary) {
      primary = button(h,asking ? Approve : Manual,asking ? L"Да, войти" : L"Переподключить…");
      dismiss = button(h,Hide,asking ? L"Нет" : L"×");
      if (!primary || !dismiss) return clear(h);
      InvalidateRect(h,nullptr,FALSE);
    }
    place(primary,edge-192,base-31,asking ? 117.f : 150.f);
    place(dismiss,edge-(asking ? 68.f : 35.f),base-31,asking ? 60.f : 27.f);
  }
  shown = slot;
}
static bool click(HWND h, HWND control, UINT id) {
  if (!control || (control != primary && control != dismiss)) return false;
  if (tabs.empty() || cur() != shown || !stopped(cur()) || id != UINT(GetDlgCtrlID(control))) return true;
  auto &page = tabs[active];
  auto &host = page.host[page.second ? 1 : 0];
  const bool login = asking && id == Approve && available(h,page,cur());
  host.retrying.cancel();
  host.hidden = id == Hide && !asking;
  clear(h);
  SetFocus(h);
  if (login) action(h,Reconnect);
  else {
    asking = id == Manual;
    sync(h,false);
  }
  return true;
}
static bool escape(HWND h) {
  // A stale card must not consume input meant for another pane.
  if (!shown || tabs.empty() || cur() != shown || !stopped(cur())) return false;
  HWND control = dismiss ? dismiss : primary;
  if (!control || !IsWindowVisible(control) || !IsWindowEnabled(control)) return false;
  return click(h,control,dismiss ? Hide : Cancel);
}
}