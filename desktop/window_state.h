#pragma once
#define UNICODE
#define NOMINMAX
#include "keys.h"
#ifdef VULPORYN_FILES_OVERLAY
#include "files_ui.h"
#endif
#include "retry.h"
#include <algorithm>
#include <atomic>
#include <cmath>
#include <d2d1.h>
#include <dwmapi.h>
#include <dwrite.h>
#include <string>
#include <vector>
#include <windows.h>
#include <windowsx.h>
#include <wrl/client.h>
using Microsoft::WRL::ComPtr;
using namespace D2D1;
struct Tab;
struct Cell {
  unsigned ch, fg, bg, flags;
};
extern "C" {
Tab *create_tab(bool, int, int);
void ssh_manager(HWND, int);
bool ssh_filter(MSG *);
Tab *ssh_new(const wchar_t *, int, const wchar_t *, int, int);
Tab *duplicate_tab(const Tab *, int, int);
bool vp_ssh_loss(const Tab *);
bool vp_take_clean_login(const Tab *);
int ssh_catalog_flags(const wchar_t *, const wchar_t *, int, const wchar_t *);
void ssh_catalog_seen(const wchar_t *, const wchar_t *, int, const wchar_t *);
Tab *vp_ssh_retry(const Tab *, int, int);
bool tab_busy(const Tab *);
void close_tab(Tab *);
bool stopped(Tab *);
int take_completion(const Tab *);
const Cell *cells(Tab *, size_t *);
void resized(Tab *, int, int);
void wheel(Tab *, int);
void mark(Tab *, int, int, bool);
const wchar_t *selection(Tab *);
void send_text(Tab *, const wchar_t *, size_t, bool);
bool vp_suggest_enabled();
void vp_suggest_enable(bool);
void vp_suggest_reset(Tab *);
void vp_suggest_typed(Tab *, unsigned);
unsigned vp_suggest_count(Tab *);
const wchar_t *vp_suggest_text(Tab *, unsigned index, unsigned field);
bool vp_suggest_accept(Tab *, unsigned index);
}
struct Remote {
  std::wstring name, address;
  unsigned color = 0;
  int auth = 0;
  std::wstring profileId;
  std::wstring muxName; // only the live tab, never persisted or replayed
  retry::State retrying;
  bool hidden = false;
  std::wstring catalogKey; // transient identity, never included in workspace titles or exports
  bool production = false, guard = false, unsaved = false;
  bool refreshPolicy() {
    if (profileId.empty()) return true;
    int flags = ssh_catalog_flags(name.c_str(), address.c_str(), auth, catalogKey.c_str());
    if (flags < 0) return false;
    // A previous guard stays attached to duplicates even if the source was deleted.
    production |= (flags & 1) != 0;
    guard |= (flags & 2) != 0;
    return true;
  }
  void freshLogin() {
    retrying.bind(retrying.grant);
    hidden = false;
    muxName.clear();
  }
  explicit operator bool() const { return !address.empty(); }
};
struct Page {
  Tab *p;
  bool cmd;
  Tab *other = nullptr;
  bool bottom = false, second = false;
  float fraction = .5f;
  std::wstring name;
  Remote host[2];
  bool viewOnly = false, suggestionsOff = false;
  ULONGLONG lockNoticeUntil = 0;
  int unread = 0;
  bool toast = false, toastSecond = false;
  const Remote &remote() const { return host[second ? 1 : 0]; }
  const wchar_t *label() const {
    if (!name.empty())
      return name.c_str();
    if (!remote().muxName.empty())
      return remote().muxName.c_str();
    if (remote())
      return remote().name.c_str();
    return cmd ? L"CMD" : L"PowerShell";
  }
  Tab *focused() const { return second ? other : p; }
  bool busy() const { return tab_busy(p) || (other && tab_busy(other)); }
};
static std::vector<Page> tabs;
static int active = 0, cols = 100, rows = 30, first = 0;
static float scale = 1, W = 1000, H = 680;
static constexpr float barHeight = 30;
static constexpr float cw = 10, ch = 21, left = 16, top = barHeight + 7;
static constexpr unsigned jade = 0x5cdeb2, bg = 0x101421, bar = 0x171d2c,
                          muted = 0x98abc0;
static std::atomic<HWND> wnd;
static std::atomic<bool> pending;
static bool drag = false, scheduled = false, dirty = false;
static int anchorX, anchorY;
static bool moved;
static constexpr UINT Wake = WM_APP + 28;
static ComPtr<ID2D1Factory> factory;
static ComPtr<IDWriteFactory> dw;
static ComPtr<IDWriteTextFormat> mono, bold, ui, symbol;
static ComPtr<ID2D1HwndRenderTarget> rt;
static ComPtr<ID2D1SolidColorBrush> brush;
static ComPtr<ID2D1Bitmap> logo;
static Tab *cur() { return tabs[active].focused(); }
static bool moving = false, dividing = false;
static HWND editor = nullptr;
static int editing = -1;
struct Area {
  float x, y, w, h;
  int nx() const { return std::max(8, int((w - left * 2) / cw)); }
  int ny() const { return std::max(2, int((h - (top - barHeight) - 10) / ch)); }
};
static float pageBottom(const Page &t) {
#ifdef VULPORYN_FILES_OVERLAY
  if (diffdock::anchor && (diffdock::anchor == t.p || diffdock::anchor == t.other))
    return H - diffdock::height(H);
#endif
  return H;
}
static float splitPoint(const Page &t) {
  return t.bottom ? barHeight + std::round((pageBottom(t) - barHeight) * t.fraction)
                  : std::round(W * t.fraction);
}
static Area baseArea(const Page &t, bool second) {
  Area a{0, barHeight, W, pageBottom(t) - barHeight};
  if (!t.other)
    return a;
  float k = splitPoint(t);
  if (t.bottom) {
    a.y = second ? k : barHeight;
    a.h = second ? pageBottom(t) - k : k - barHeight;
  } else {
    a.x = second ? k : 0;
    a.w = second ? W - k : k;
  }
  return a;
}
#ifdef VULPORYN_FILES_OVERLAY
int files_height(const Tab *tab);
namespace monitor_ui { static void reserve(const Tab *, Area &); }
#endif
static Area rawArea(const Page &t, bool second) {
  Area a=baseArea(t,second);
#ifdef VULPORYN_FILES_OVERLAY
  monitor_ui::reserve(second?t.other:t.p,a);
#endif
  return a;
}
static Area area(const Page &t, bool second) {
  Area a = rawArea(t, second);
#ifdef VULPORYN_FILES_OVERLAY
  if (!tabs.empty() && &t == &tabs[active]) {
    float reserved = std::clamp(files_height(second ? t.other : t.p) / scale,
                                0.f, std::max(0.f, a.h));
    a.y += reserved;
    a.h -= reserved;
  }
#endif
  return a;
}
static bool onDivider(const Page &t, float x, float y) {
  return t.other && y >= barHeight && y < pageBottom(t) &&
         std::abs((t.bottom ? y : x) - splitPoint(t)) <= 5;
}
static bool paneAt(const Page &t, float x, float y) {
  return t.other && (t.bottom ? y : x) > splitPoint(t);
}
static void fail(const wchar_t *m) {
  MessageBox(wnd.load(), m, L"Vulporyn", MB_ICONERROR);
}

#include "file_drop.h"
