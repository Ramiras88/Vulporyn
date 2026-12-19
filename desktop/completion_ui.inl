// Included by window.cpp. Only the result and pane side live on the page;
// no indexes or Rust pointers survive a tab move, close or reconnect.
namespace completion {
constexpr UINT_PTR Timer = 25;
constexpr int Follow = 4451, Dismiss = 4452;
static HWND jump, dismiss;
static ULONGLONG until;
static int result;

static int target() {
  for (int i = 0; i < int(tabs.size()); ++i)
    if (tabs[i].toast) return i;
  return -1;
}
static void hide(HWND h) {
  for (auto &page : tabs) page.toast = false;
  until = 0;
  KillTimer(h, Timer);
  if (jump) DestroyWindow(jump);
  if (dismiss) DestroyWindow(dismiss);
  jump = dismiss = nullptr;
  InvalidateRect(h, nullptr, FALSE);
}
static void arrange(HWND h) {
  if (!tabs.empty()) {
    tabs[active].unread = 0;
    tabs[active].toast = false;
  }
  if (!jump) return;
  if (target() < 0 || GetTickCount64() >= until) return hide(h);
  const int x = int((W - 265) * scale), y = int(40 * scale);
  const int width = int(222 * scale), height = int(38 * scale);
  SetWindowPos(jump, HWND_TOP, x, y, width, height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
  SetWindowPos(dismiss, HWND_TOP, x + width, y, int(33 * scale), height, SWP_NOACTIVATE | SWP_SHOWWINDOW);
}
static void receive(HWND h) {
  int latest = -1;
  for (int i = 0; i < int(tabs.size()); ++i) {
    auto &page = tabs[i];
    for (auto pane : {page.p, page.other}) {
      if (!pane) continue;
      int code = take_completion(pane);
      if ((code != 1 && code != 2) || i == active || stopped(pane)) continue;
      page.unread = code;
      page.toastSecond = pane == page.other;
      latest = i;
    }
  }
  if (latest < 0) return;
  // Coalesce bursts into one toast. Other pages retain their own marks.
  hide(h);
  auto &page = tabs[latest];
  page.toast = true;
  result = page.unread;
  auto button = [h](int id, const wchar_t *title) {
    return CreateWindowW(L"BUTTON", title, WS_CHILD | BS_OWNERDRAW,
                         0, 0, 0, 0, h, HMENU(INT_PTR(id)), GetModuleHandle(nullptr), nullptr);
  };
  jump = button(Follow, result == 1 ? L"Команда завершена · Перейти" : L"Ошибка команды · Перейти");
  dismiss = button(Dismiss, L"Скрыть уведомление");
  until = GetTickCount64() + 5000;
  if (!jump || !dismiss || !SetTimer(h, Timer, 5000, nullptr)) return hide(h);
  arrange(h);
}
static bool draw(const DRAWITEMSTRUCT &item) {
  if (!jump || (item.hwndItem != jump && item.hwndItem != dismiss)) return false;
  HDC dc = item.hDC;
  int saved = SaveDC(dc);
  RECT r = item.rcItem;
  const bool close = item.hwndItem == dismiss;
  const int offset = close ? int(222 * scale) : 0;
  SelectObject(dc, GetStockObject(DC_BRUSH));
  SelectObject(dc, GetStockObject(DC_PEN));
  SetDCBrushColor(dc, RGB(16, 20, 33));
  FillRect(dc, &r, HBRUSH(GetStockObject(DC_BRUSH)));
  SetDCBrushColor(dc, RGB(32, 44, 63));
  SetDCPenColor(dc, RGB(68, 87, 114));
  SetBkMode(dc, TRANSPARENT);
  RoundRect(dc, -offset, 0, int(222 * scale) + int(33 * scale) - offset, r.bottom,
            int(12 * scale), int(12 * scale));
  HFONT font = CreateFontW(-int(13 * scale), 0, 0, 0, FW_NORMAL, FALSE, FALSE, FALSE,
                           DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0, L"Segoe UI");
  SelectObject(dc, font);
  auto label = [&](int start, int end, const wchar_t *s, COLORREF color) {
    RECT line{LONG(start * scale), 0, LONG(end * scale), r.bottom};
    SetTextColor(dc, color);
    DrawTextW(dc, s, -1, &line, DT_CENTER | DT_SINGLELINE | DT_VCENTER | DT_NOPREFIX);
  };
  const auto green = RGB(92, 222, 178);
  if (close) label(0, 33, L"×", RGB(187, 203, 222));
  else {
    label(6, 28, result == 1 ? L"✓" : L"!", result == 1 ? green : RGB(255, 139, 138));
    label(28, 155, result == 1 ? L"Команда завершена" : L"Ошибка команды", RGB(234, 241, 252));
    label(157, 222, L"Перейти", green);
  }
  RestoreDC(dc, saved);
  DeleteObject(font);
  return true;
}
} // namespace completion
