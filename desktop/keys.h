#pragma once
#include <algorithm>
#include <array>
#include <filesystem>
#include <string>
#include <windows.h>
#include <windowsx.h>
#include <commctrl.h>
#ifdef VP_PORTABLE
#include "portable.h"
#endif
namespace keys {
using S = std::wstring;
enum Id {
  Left,
  Right,
  Up,
  Down,
  Next,
  Prev,
  Toggle,
  Tab1,
  Tab2,
  Tab3,
  Tab4,
  Tab5,
  Tab6,
  Tab7,
  Tab8,
  Tab9,
  Power,
  Cmd,
  Name,
  Clone,
  Side,
  Stack,
  ClosePart,
  Close,
  Palette,
  Library,
  Copy,
  CopySel,
  Paste,
  Paste2,
  Paste3,
  PgUp,
  PgDown,
  Settings,
  NewProfile,
  EditProfile,
  Star,
  SelectAll,
  Upload,
  FilePaste,
  Browser,
  Dual,
  QuickCopy,
  QuickPaste,
  OutputSearch,
  Commands,
  FixLayout,
  Suggest,
  Count
};
constexpr int C = 256, A = 512, H = 1024, CH = C | H;
struct Item {
  const wchar_t *name;
  int key;
};
constexpr Item items[] = {{L"Область слева", A + VK_LEFT},
                          {L"Область справа", A + VK_RIGHT},
                          {L"Область сверху", A + VK_UP},
                          {L"Область снизу", A + VK_DOWN},
                          {L"Следующая вкладка", C + VK_TAB},
                          {L"Предыдущая вкладка", CH + VK_TAB},
                          {L"Другая область", CH + 'J'},
                          {L"Вкладка 1", A + '1'},
                          {L"Вкладка 2", A + '2'},
                          {L"Вкладка 3", A + '3'},
                          {L"Вкладка 4", A + '4'},
                          {L"Вкладка 5", A + '5'},
                          {L"Вкладка 6", A + '6'},
                          {L"Вкладка 7", A + '7'},
                          {L"Вкладка 8", A + '8'},
                          {L"Вкладка 9", A + '9'},
                          {L"Новый PowerShell", CH + 'T'},
                          {L"Новый CMD", CH + 'D'},
                          {L"Переименовать вкладку", CH + 'R'},
                          {L"Дублировать сеанс", CH + 'K'},
                          {L"Области рядом", CH + 'E'},
                          {L"Одна над другой", CH + 'O'},
                          {L"Закрыть область", CH + 'X'},
                          {L"Закрыть вкладку", CH + 'W'},
                          {L"SSH · палитра", C + 'K'},
                          {L"SSH · каталог", CH + 'S'},
                          {L"Копировать", CH + 'C'},
                          {L"Копировать при выделении", C + 'C'},
                          {L"Вставить", C + 'V'},
                          {L"Вставить · 2", CH + 'V'},
                          {L"Вставить · 3", H + VK_INSERT},
                          {L"История вверх", H + VK_PRIOR},
                          {L"История вниз", H + VK_NEXT},
                          {L"Горячие клавиши", CH + VK_OEM_COMMA},
                          {L"SSH · новый профиль", C + 'N'},
                          {L"SSH · изменить профиль", VK_F2},
                          {L"SSH · избранное в списке", VK_SPACE},
                          {L"SSH · выделить текст", C + 'A'},
                          {L"SFTP · выбрать файлы", CH + 'U'},
                          {L"SFTP · файлы из буфера", A + 'V'},
                          {L"SFTP · файлы сервера", CH + 'F'},
                          {L"SFTP · две панели", CH + 'G'},
                          {L"SFTP · быстро скопировать", C + A + 'C'},
                          {L"SFTP · вставить файлы", C + A + 'V'},
                          {L"Поиск по выводу", CH + 'L'},
                          {L"Команды", CH + 'B'},
                          {L"Исправить раскладку", CH + 'Y'},
                          {L"Список подсказок команд", C + VK_SPACE}};
static_assert(std::size(items) == Count);
using Map = std::array<int, Count>;
#ifdef VP_PORTABLE
Map loadPortable();
bool savePortable(const Map &);
#endif
inline Map defaults() {
  Map v{};
  for (int i = 0; i < Count; i++)
    v[i] = items[i].key;
  return v;
}
inline Map current = defaults();
inline S label(int n) {
  if (!n)
    return L"—";
  S s;
  if (n & C)
    s += L"Ctrl+";
  if (n & H)
    s += L"Shift+";
  if (n & A)
    s += L"Alt+";
  int k = n & 255;
  if (k >= VK_F1 && k <= VK_F12)
    return s + L"F" + std::to_wstring(k - VK_F1 + 1);
  switch (k) {
  case VK_LEFT:
    return s + L"←";
  case VK_UP:
    return s + L"↑";
  case VK_DOWN:
    return s + L"↓";
  case VK_RIGHT:
    return s + L"→";
  case VK_PRIOR:
    return s + L"Page Up";
  case VK_NEXT:
    return s + L"Page Down";
  case VK_INSERT:
    return s + L"Insert";
  case VK_HOME:
    return s + L"Home";
  case VK_END:
    return s + L"End";
  case VK_SPACE:
    return s + L"Space";
  case VK_TAB:
    return s + L"Tab";
  case VK_OEM_COMMA:
    return s + L",";
  case VK_OEM_PERIOD:
    return s + L".";
  default:
    return s + wchar_t(k);
  }
}
inline bool valid(int id, int n, bool portableRules = false) {
  if (!n)
    return true;
  if (n < 0 || n > 2047)
    return false;
  int k = n & 255;
  bool f = k >= VK_F1 && k <= VK_F12;
  if ((n & A) && (n & C) && (portableRules ? f : id != QuickCopy && id != QuickPaste))
    return false;
  if ((n & A) && (k == VK_F4 || k == VK_TAB || k == VK_SPACE || k == VK_ESCAPE))
    return false;
  if ((n == C + 'C' && id != CopySel) || (k == VK_F4 && (n & C)))
    return false;
  if (f)
    return true;
  if (n == VK_SPACE && id == Star)
    return true;
  if (!(n & (A | C)) &&
      !(n & H && (k == VK_INSERT || k == VK_PRIOR || k == VK_NEXT)))
    return false;
  return (k >= 'A' && k <= 'Z') || (k >= '0' && k <= '9') ||
         (k >= VK_PRIOR && k <= VK_DOWN) || k == VK_TAB || k == VK_INSERT ||
         k == VK_OEM_COMMA || k == VK_OEM_PERIOD || k == VK_SPACE;
}
inline int chord(const MSG &m) {
  auto held = [](int k) { return GetKeyState(k) < 0; };
  if (held(VK_LWIN) || held(VK_RWIN) || (held(VK_RMENU) && held(VK_CONTROL)))
    return -1;
  return int(m.wParam) | (held(VK_CONTROL) ? C : 0) | (held(VK_SHIFT) ? H : 0) |
         ((held(VK_MENU) ||
           (m.message == WM_SYSKEYDOWN && (m.lParam & (1L << 29))))
              ? A
              : 0);
}
inline int find(int n) {
  if (n > 0)
    for (int i = 0; i < Count; i++)
      if (current[i] == n)
        return i;
  return -1;
}
inline S hint(int i) { return current[i] ? L"\t" + label(current[i]) : L""; }
inline void menuItem(HMENU m, int cmd, const wchar_t *title, int i) {
  AppendMenuW(m, MF_STRING, cmd, (S(title) + hint(i)).c_str());
}
inline std::filesystem::path path() {
#ifdef VP_PORTABLE
  if (portable::active()) return {};
#endif
  wchar_t b[32768];
  auto n = GetEnvironmentVariableW(L"VULPORYN_TEST_DIR", b, 32768);
  bool test = n != 0;
  if (!test)
    n = GetEnvironmentVariableW(L"LOCALAPPDATA", b, 32768);
  if (!n || n >= 32768)
    return {};
  std::filesystem::path p(b);
  if (!p.is_absolute())
    return {};
  if (!test)
    p /= L"Vulporyn";
  return p / L"keys-v1.bin";
}
inline bool readLocal(Map &out) {
  auto p = path();
  if (p.empty())
    return false;
  HANDLE f =
      CreateFileW(p.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                  nullptr, OPEN_EXISTING, 0, nullptr);
  if (f == INVALID_HANDLE_VALUE)
    return GetLastError() == ERROR_FILE_NOT_FOUND || GetLastError() == ERROR_PATH_NOT_FOUND;
  DWORD bytes = 0;
  Map v = defaults();
  LARGE_INTEGER length{};
  const DWORD size = GetFileSizeEx(f, &length) && !length.HighPart ? length.LowPart : 0;
  const DWORD legacy = Upload * sizeof(int);
  bool ok = (size == sizeof v || size == legacy || size == Browser * sizeof(int) ||
             size == Dual * sizeof(int) || size == OutputSearch * sizeof(int) ||
             size == Commands * sizeof(int) || size == FixLayout * sizeof(int) ||
             size == Suggest * sizeof(int)) &&
            ReadFile(f, v.data(), size, &bytes, nullptr) && bytes == size;
  CloseHandle(f);
  if (!ok)
    return false;
  if (size < sizeof v)
    for (int i = int(size / sizeof(int)); i < Count; i++)
      if (std::find(v.begin(), v.begin() + i, v[i]) != v.begin() + i)
        v[i] = 0;
  for (int i = 0; i < Count; i++)
    if (!valid(i, v[i]) ||
        (v[i] && std::find(v.begin(), v.begin() + i, v[i]) != v.begin() + i))
      return false;
  out = v;
  return true;
}
inline void load() {
#ifdef VP_PORTABLE
  if (portable::active()) {
    current = loadPortable();
    return;
  }
#endif
  readLocal(current);
}
inline bool store(Map v) {
#ifdef VP_PORTABLE
  if (portable::active()) {
    if (!savePortable(v)) return false;
    current = v;
    return true;
  }
#endif
  auto p = path();
  if (p.empty())
    return false;
  std::error_code ec;
  std::filesystem::create_directories(p.parent_path(), ec);
  if (ec)
    return false;
  auto t =
      p.wstring() + L"." + std::to_wstring(GetCurrentProcessId()) + L".tmp";
  HANDLE f =
      CreateFileW(t.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, 0, nullptr);
  if (f == INVALID_HANDLE_VALUE)
    return false;
  DWORD bytes = 0;
  bool ok = WriteFile(f, v.data(), sizeof v, &bytes, nullptr) &&
            bytes == sizeof v && FlushFileBuffers(f);
  CloseHandle(f);
  if (!ok || !MoveFileExW(t.c_str(), p.c_str(),
                          MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
    DeleteFileW(t.c_str());
    return false;
  }
  current = v;
  return true;
}
inline HWND popup = nullptr;
inline int row = 0, offset = 0, visible = 10, unit = 34;
inline bool recording = false;
inline S note;
inline void change(int n) {
  int other = find(n);
  if (other >= 0 && other != row) {
    note = S(L"Занято: ") + items[other].name;
    return;
  }
  bool portableRules = false;
#ifdef VP_PORTABLE
  portableRules = portable::active();
#endif
  if (!valid(row, n, portableRules)) {
    note = L"Нужно Ctrl или Alt с клавишей либо F1–F12";
    return;
  }
  auto v = current;
  v[row] = n;
  if (!store(v)) {
    note = L"Не удалось сохранить настройки";
    return;
  }
  recording = false;
  // Manager shortcuts do not apply to a focused terminal. CopySel also
  // leaves the key to the application when nothing is selected.
  const bool terminal = row != CopySel && (row < NewProfile || row >= Upload);
  const bool common = (n >= VK_F1 && n <= VK_F12) || (n >= C + 'A' && n <= C + 'Z');
  note = terminal && common
             ? L"Сохранено · " + label(n) + L" теперь получает Vulporyn, а не терминал"
             : L"Сохранено";
}
inline void repaint() {
  offset = std::clamp(offset, std::max(0, row - visible + 1),
                      std::min(row, Count - visible));
  InvalidateRect(popup, nullptr, FALSE);
}
inline void reset() {
  if (MessageBoxW(popup, L"Вернуть все исходные сочетания?", L"Горячие клавиши",
                  MB_YESNO | MB_DEFBUTTON2) == IDYES) {
    recording = false;
    note = store(defaults()) ? L"Восстановлены исходные сочетания"
                             : L"Ошибка сохранения";
  }
  repaint();
}
inline bool filter(MSG &m) {
  if (!popup || m.hwnd != popup ||
      (m.message != WM_KEYDOWN && m.message != WM_SYSKEYDOWN))
    return false;
  int k = int(m.wParam);
  if (k == VK_MENU || k == VK_CONTROL || k == VK_SHIFT || k == VK_LWIN ||
      k == VK_RWIN)
    return true;
  int n = chord(m);
  if (n == A + VK_F4)
    return false;
  if (m.lParam & (1L << 30) && k != VK_UP && k != VK_DOWN)
    return true;
  note.clear();
  if (k == VK_ESCAPE) {
    if (!recording) {
      DestroyWindow(popup);
      return true;
    }
    recording = false;
  } else if (k == VK_DELETE)
    change(0);
  else if (recording)
    change(n);
  else if (k == VK_RETURN)
    recording = true;
  else if (k == VK_BACK)
    change(items[row].key);
  else if (n == C + 'R')
    reset();
  else
    row = std::clamp(row + (k == VK_UP      ? -1
                            : k == VK_DOWN  ? 1
                            : k == VK_PRIOR ? -visible
                            : k == VK_NEXT  ? visible
                            : k == VK_HOME  ? -Count
                            : k == VK_END   ? Count
                                            : 0),
                     0, int(Count) - 1);
  repaint();
  return true;
}
// File panes are owned popups, not children: disabling the terminal alone
// leaves them clickable and able to cover the settings window.
inline LRESULT CALLBACK modalGuard(HWND h, UINT m, WPARAM w, LPARAM l,
                                    UINT_PTR id, DWORD_PTR isPane) {
  if (m == WM_NCDESTROY)
    RemoveWindowSubclass(h, modalGuard, id);
  if (!isPane && m == WM_CLOSE)
    return 0;
  if (isPane && m == WM_WINDOWPOSCHANGING) {
    // files_sync may try to show a pane again during a move or relayout.
    auto &flags = reinterpret_cast<WINDOWPOS *>(l)->flags;
    flags = (flags & ~SWP_SHOWWINDOW) | SWP_NOZORDER | SWP_NOACTIVATE;
  }
  return DefSubclassProc(h, m, w, l);
}
inline BOOL CALLBACK suspendPane(HWND h, LPARAM owner) {
  wchar_t name[64];
  if (GetWindow(h, GW_OWNER) == HWND(owner) && IsWindowVisible(h) &&
      IsWindowEnabled(h) && GetClassNameW(h, name, 64) &&
      !lstrcmpW(name, L"VulporynFiles") &&
      SetWindowSubclass(h, modalGuard, UINT_PTR(popup), 1)) {
    EnableWindow(h, FALSE);
    ShowWindow(h, SW_HIDE);
  }
  return TRUE;
}
inline BOOL CALLBACK resumePane(HWND h, LPARAM owner) {
  if (GetWindow(h, GW_OWNER) == HWND(owner) &&
      RemoveWindowSubclass(h, modalGuard, UINT_PTR(popup)))
    EnableWindow(h, TRUE);
  return TRUE;
}
inline LRESULT CALLBACK proc(HWND h, UINT m, WPARAM w, LPARAM l) {
  switch (m) {
  case WM_ERASEBKGND:
    return 1;
  case WM_DESTROY: {
    auto owner = GetWindow(h, GW_OWNER);
    if (IsWindow(owner) && RemoveWindowSubclass(owner, modalGuard, UINT_PTR(h))) {
      EnumThreadWindows(GetCurrentThreadId(), resumePane, LPARAM(owner));
      // Restore only panes still belonging to live sessions on the active tab.
      PostMessageW(owner, WM_APP + 79, 0, 0);
      EnableWindow(owner, TRUE);
      SetActiveWindow(owner);
      SetFocus(owner);
    }
    popup = nullptr;
    return 0;
  }
  case WM_MOUSEWHEEL:
    if (!recording) {
      row = std::clamp(row + (GET_WHEEL_DELTA_WPARAM(w) > 0 ? -3 : 3), 0,
                       int(Count) - 1);
      offset = std::clamp(offset + (GET_WHEEL_DELTA_WPARAM(w) > 0 ? -3 : 3), 0,
                          Count - visible);
      note.clear();
      repaint();
    }
    return 0;
  case WM_LBUTTONDOWN: {
    int x = GET_X_LPARAM(l), y = GET_Y_LPARAM(l);
    RECT r;
    GetClientRect(h, &r);
    note.clear();
    if (y < unit * 2) {
      if (x > r.right - unit * 2)
        DestroyWindow(h);
      else
        SendMessageW(h, WM_NCLBUTTONDOWN, HTCAPTION, 0);
      return 0;
    }
    int i = y / unit - 2;
    if (i < visible) {
      row = offset + i;
      recording = true;
    } else if (i == visible + 1 && x > r.right - 5 * unit)
      reset();
    else
      recording = false;
    repaint();
    return 0;
  }
  case WM_PAINT: {
    PAINTSTRUCT ps;
    HDC out = BeginPaint(h, &ps);
    RECT r;
    GetClientRect(h, &r);
    int width = r.right, u = unit;
    HDC dc = CreateCompatibleDC(out);
    auto bm = CreateCompatibleBitmap(out, width, r.bottom);
    auto old = SelectObject(dc, bm);
    SetBkMode(dc, TRANSPARENT);
    auto fill = [&](int x, int y, int x2, int y2, COLORREF col) {
      RECT z{x, y, x2, y2};
      SetDCBrushColor(dc, col);
      FillRect(dc, &z, (HBRUSH)GetStockObject(DC_BRUSH));
    };
    auto font = [&](int size, int weight) {
      return CreateFontW(-MulDiv(size, u, 34), 0, 0, 0, weight, 0, 0, 0,
                         DEFAULT_CHARSET, 0, 0, CLEARTYPE_QUALITY, 0,
                         L"Segoe UI");
    };
    auto body = font(14, 400), title = font(18, 600),
         captionFont = font(12, 400);
    auto prev = SelectObject(dc, body);
    constexpr auto ink = RGB(229, 236, 245), muted = RGB(162, 178, 201),
                   green = RGB(92, 222, 178), base = RGB(24, 30, 46);
    auto text = [&](int x, int y, int x2, const S &s, COLORREF color,
                    bool right = false) {
      RECT b{x, y, x2, y + u};
      SetTextColor(dc, color);
      DrawTextW(dc, s.c_str(), -1, &b,
                DT_NOPREFIX | DT_SINGLELINE | DT_END_ELLIPSIS | DT_VCENTER |
                    (right ? DT_RIGHT : 0));
    };
    fill(0, 0, width, r.bottom, base);
    SelectObject(dc, title);
    text(u / 2, u / 6, width - u * 2, L"Горячие клавиши", ink);
    text(width - u * 2, u / 6, width - u / 2, L"×", muted, true);
    SelectObject(dc, captionFont);
    text(u / 2, u, width - u, L"Выберите действие и нажмите новое сочетание",
         muted);
    text(width - 3 * u, u, width - u / 2,
         std::to_wstring(row + 1) + L" / " + std::to_wstring(Count), muted,
         true);
    SelectObject(dc, body);
    for (int i = 0; i < visible; i++) {
      int j = i + offset, y = (2 + i) * u;
      bool sel = row == j;
      fill(0, y, width, y + u, sel ? RGB(31, 63, 64) : RGB(16, 20, 33));
      if (sel)
        fill(0, y, 3, y + u, green);
      text(u / 2, y, width - 6 * u, items[j].name, ink);
      text(width - 6 * u, y, width - u / 2,
           sel && recording ? L"Нажмите клавиши…" : label(current[j]),
           sel || current[j] != items[j].key ? green : muted, true);
    }
    int y = (visible + 2) * u;
    fill(width - 4, 2 * u + offset * visible * u / Count, width,
         2 * u + (offset + visible) * visible * u / Count, muted);
    SelectObject(dc, captionFont);
    text(u / 2, y, width - u / 2,
         note.empty() ? L"↑ ↓  Выбор      Enter  Изменить      Del  Убрать     "
                        L" Backspace  Вернуть"
                      : note,
         note.empty() ? muted : ink);
    text(u / 2, y + u, width - 5 * u,
         recording ? L"Esc  Отменить запись"
                   : L"Esc  Закрыть   ·   Изменения сохраняются сразу",
         muted);
    text(width - 5 * u, y + u, width - u / 2, L"Сбросить всё  Ctrl+R", green,
         true);
    BitBlt(out, 0, 0, width, r.bottom, dc, 0, 0, SRCCOPY);
    SelectObject(dc, prev);
    SelectObject(dc, old);
    DeleteObject(bm);
    DeleteObject(body);
    DeleteObject(title);
    DeleteObject(captionFont);
    DeleteDC(dc);
    EndPaint(h, &ps);
    return 0;
  }
  }
  return DefWindowProcW(h, m, w, l);
}
inline void show(HWND owner) {
  if (popup) {
    SetActiveWindow(popup);
    SetFocus(popup);
    return;
  }
  if (!IsWindowEnabled(owner))
    return;
  WNDCLASSW c{};
  c.lpfnWndProc = proc;
  c.hInstance = GetModuleHandleW(nullptr);
  c.lpszClassName = L"VulporynKeys";
  c.hCursor = LoadCursor(nullptr, IDC_ARROW);
  c.style = CS_DROPSHADOW;
  RegisterClassW(&c);
  RECT r;
  GetWindowRect(owner, &r);
  MONITORINFO info{sizeof info};
  GetMonitorInfo(MonitorFromWindow(owner, MONITOR_DEFAULTTONEAREST), &info);
  auto a = info.rcWork;
  unit = std::max(
      1, std::min({MulDiv(34, GetDpiForWindow(owner), 96),
                   int(a.right - a.left) / 16, int(a.bottom - a.top) / 9}));
  visible = std::min(12, int(a.bottom - a.top) / unit - 5);
  int w = 16 * unit, d = unit * (visible + 4);
  row = offset = 0;
  recording = false;
  note.clear();
  popup = CreateWindowExW(
      WS_EX_TOOLWINDOW, c.lpszClassName, L"Горячие клавиши", WS_POPUP,
      std::clamp((r.left + r.right - w) / 2, a.left, a.right - w),
      std::clamp((r.top + r.bottom - d) / 2, a.top, a.bottom - d), w, d, owner,
      nullptr, c.hInstance, nullptr);
  if (popup) {
    if (!SetWindowSubclass(owner, modalGuard, UINT_PTR(popup), 0)) {
      DestroyWindow(popup);
      return;
    }
    EnableWindow(owner, FALSE);
    EnumThreadWindows(GetCurrentThreadId(), suspendPane, LPARAM(owner));
    ShowWindow(popup, SW_SHOW);
    SetActiveWindow(popup);
    SetFocus(popup);
  }
}
} // namespace keys