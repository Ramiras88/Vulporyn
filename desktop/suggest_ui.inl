extern "C" void vp_hint_policy(bool popular, int minimum);
namespace hint_settings {
enum Command { Inline = 50033, Popular, History, Count, Priority, Min2, Min3, Min4, Mute };
struct Options {
  bool popular = true, remote = false, showCount = false, popularFirst = false;
  int minimum = 2;
  constexpr int flags(bool granted) const {
    return (popular ? 1 : 0) | (remote && granted ? 2 : 0) | (popularFirst ? 4 : 0);
  }
};
static Options options;
} // namespace hint_settings

// Pane-local presentation only. The prefix and editor state live in Rust.
namespace suggest_ui {
constexpr float countWidth(int n) { return n < 10 ? 36.f : n < 100 ? 44.f : 54.f; }
constexpr bool countFits(bool enabled, int n, float room) {
  return enabled && n > 0 && room >= countWidth(n) + 6;
}
struct Frame {
  float x = 0, y = 0;
  int room = 0;
};
static bool locate(Area pane, const Cell *grid, size_t len, Frame &f) {
  const int nx = pane.nx();
  if (!grid || len != size_t(nx * pane.ny())) return false;
  size_t caret = len;
  for (size_t i = 0; i < len; ++i) {
    if (grid[i].flags & 2) return false;
    if (grid[i].flags & 1) caret = i;
  }
  if (caret == len) return false;
  const int col = int(caret % nx);
  for (size_t i = caret; i < caret + nx - col; ++i)
    if (grid[i].ch != ' ' || grid[i].bg != bg || (grid[i].flags & 8)) return false;
  f.x = pane.x + left + col * cw;
  f.y = pane.y + top - barHeight + float(caret / nx) * ch;
  f.room = std::min(nx - col, int((pane.x + pane.w - f.x) / cw));
  return f.room > 0 && f.y + ch <= pane.y + pane.h;
}
constexpr float pitch = 28, pad = 4, gap = 4;
struct Popup {
  float x = 0, y = 0, w = 0, h = 0;
  int rows = 0, first = 0;
};
static Popup place(Area pane, Frame f, int count, int index, int first) {
  const float above = f.y - pane.y, below = pane.y + pane.h - f.y - ch;
  const int wanted = std::min(5, count);
  const bool up = below < wanted * pitch + gap + 2 * pad && above > below;
  const int n = std::min(wanted, int(((up ? above : below) - gap - 2 * pad) / pitch));
  if (n <= 0 || pane.w < 96) return {};
  const float w = std::min(357.f, pane.w - 8), h = n * pitch + 2 * pad;
  return {std::clamp(f.x, pane.x + 4, std::max(pane.x + 4, pane.x + pane.w - w - 4)),
          up ? f.y - gap - h : f.y + ch + gap, w, h, n,
          std::clamp(first, std::max(0, index - n + 1), std::min(index, count - n))};
}
// Only one pane can own a painted hint. Never retain text or a borrowed pointer.
struct Display {
  Tab *owner = nullptr;
  Frame frame;
  Popup popup;
  float countX = 0;
  int count = 0, index = 0;
  bool expanded = false;
};
static Display hint;
static void reset(HWND h) {
  if (!hint.owner) return;
  // Layout can run after removal. tabInputLocked also rejects retired pointers.
  if (!tabInputLocked(hint.owner)) vp_suggest_reset(hint.owner);
  const bool visible = hint.count != 0;
  hint = {};
  if (visible) redrawSuggestions(h, false);
}
static bool ready(HWND h) {
  return vp_suggest_enabled() && hint_settings::options.popular && !tabs.empty() && !tabs[active].suggestionsOff &&
         !files::hover && editorFocused(h, false) && cur() && !stopped(cur());
}
static void typed(HWND h, unsigned c) {
  if ((c != VK_BACK && (c < 32 || c > 126)) || !ready(h)) {
    reset(h);
    return;
  }
  if (hint.owner != cur()) reset(h);
  hint.owner = cur();
  hint.count = hint.index = 0; // previous pixels cannot authorize a new edit
  hint.popup = {};
  vp_suggest_typed(cur(), c);
  redrawSuggestions(h, false);
}
static std::wstring field(int i, unsigned which) {
  const auto *s = vp_suggest_text(hint.owner, i, which);
  return s ? s : L"";
}
static void paint(HWND h, Tab *tab, Area pane, const Cell *grid, size_t len) {
  if (!hint.owner) return;
  if (hint.owner != tab || !ready(h)) { reset(h); return; }
  const int count = int(vp_suggest_count(tab));
  if (!count || !locate(pane, grid, len, hint.frame)) {
    // While typing, PSReadLine may not have echoed the last key yet.
    if (hint.count) reset(h);
    return;
  }
  hint.count = 0;
  hint.countX = 0;
  const auto &f = hint.frame;
  if (!hint.expanded) {
    const auto suffix = field(0, 1);
    // Never let Right accept a hidden tail in a narrow split.
    if (suffix.empty() || suffix.size() > size_t(f.room)) return;
    for (size_t i = 0; i < suffix.size(); ++i) {
      const wchar_t glyph[] = {suffix[i], 0};
      text(f.x + float(i) * cw, f.y, glyph, 0x97a5bc, mono.Get(), cw);
    }
    const float used = float(suffix.size()) * cw;
    if (countFits(hint_settings::options.showCount, count, f.room * cw - used) &&
        place(pane, f, count, 0, 0).rows) {
      hint.countX = f.x + used + 6;
      const float width = countWidth(count);
      box(hint.countX, f.y, width, ch, 0x384f65, 4);
      box(hint.countX + 1, f.y + 1, width - 2, ch - 2, 0x213342, 3);
      text(hint.countX + 6, f.y + 1, (std::to_wstring(count) + L" ⌄").c_str(),
           0xb1ffdf, ui.Get(), width - 6);
    }
  } else {
    hint.index = std::min(hint.index, count - 1);
    auto &p = hint.popup;
    p = place(pane, f, count, hint.index, p.first);
    if (!p.rows) return;
    box(p.x, p.y, p.w, p.h, 0x45526a, 5);
    box(p.x + 1, p.y + 1, p.w - 2, p.h - 2, 0x1a2131, 4);
    const float body = p.w - 24, desc = p.w >= 202 ? std::min(124.f, body * .39f) : 0;
    for (int j = 0; j < p.rows; ++j) {
      const int i = p.first + j;
      const bool selected = i == hint.index;
      const float y = p.y + pad + pitch * j;
      if (selected) box(p.x + pad, y, p.w - 2 * pad, pitch, 0x21453f, 2);
      auto command = field(i, 0);
      const float width = body - (desc ? desc + 8 : 0);
      const int chars = int(width / cw);
      if (int(command.size()) > chars) command = L"…" + command.substr(command.size() - chars + 1);
      text(p.x + 12, y + 3, command.c_str(), selected ? 0xb1ffdf : 0xe0e7f2, mono.Get(), width);
      if (desc) text(p.x + p.w - 12 - desc, y + 4, field(i, 2).c_str(),
                     selected ? 0xb2e8d7 : 0xb4c3d6, ui.Get(), desc);
    }
    if (count > p.rows) {
      const float unit = p.rows * pitch / count;
      box(p.x + p.w - 4, p.y + pad + p.first * unit, 2, p.rows * unit, 0x65768d);
    }
  }
  hint.count = count;
}
// Do not consume a conditional terminal key on stale geometry or a child PTY.
static bool live(HWND h, bool opening) {
  if (!hint.owner || !ready(h) || hint.owner != cur()) return false;
  const int n = int(vp_suggest_count(cur()));
  if (!n || (!opening && n != hint.count)) return false;
  const auto &page = tabs[active];
  const auto pane = area(page, page.second);
  size_t len = 0;
  auto grid = cells(cur(), &len);
  Frame f;
  if (!locate(pane, grid, len, f)) return false;
  if (opening) {
    if (!place(pane, f, n, 0, 0).rows) return false;
  } else if (f.x != hint.frame.x || f.y != hint.frame.y || f.room != hint.frame.room) return false;
  return singleShell(cur());
}
static bool pointer(HWND h, float x, float y, int delta) {
  if (!delta && hint.count && !hint.expanded && hint.countX &&
      x >= hint.countX && x < hint.countX + countWidth(hint.count) &&
      y >= hint.frame.y && y < hint.frame.y + ch) {
    if (!live(h, false)) { reset(h); return true; }
    hint.expanded = true;
    hint.index = 0;
    redrawSuggestions(h, true);
    return true;
  }
  auto &p = hint.popup;
  if (!hint.count || !hint.expanded || !p.rows || x < p.x || x >= p.x + p.w ||
      y < p.y || y >= p.y + p.h) return false;
  if (!live(h, false)) { reset(h); return false; }
  if (delta) {
    p.first = std::clamp(p.first + (delta < 0 ? 1 : -1), 0, hint.count - p.rows);
    hint.index = std::clamp(hint.index, p.first, p.first + p.rows - 1);
    redrawSuggestions(h, true);
  } else if (y >= p.y + pad && y < p.y + p.h - pad) {
    vp_suggest_accept(cur(), p.first + int((y - p.y - pad) / pitch));
    reset(h);
  }
  return true;
}
static bool pendingChar(int key, int code) {
  if (key == VK_SHIFT || key == VK_CONTROL || key == VK_MENU ||
      (key >= VK_LSHIFT && key <= VK_RMENU)) return true;
  if (code < 0 || (code & (keys::C | keys::A))) return false;
  return key == VK_BACK || key == VK_SPACE || (key >= '0' && key <= '9') ||
         (key >= 'A' && key <= 'Z') || (key >= VK_NUMPAD0 && key <= VK_DIVIDE) ||
         (key >= VK_OEM_1 && key <= VK_OEM_3) || (key >= VK_OEM_4 && key <= VK_OEM_8) ||
         key == VK_OEM_102 || key == VK_PACKET;
}
static bool keyDown(HWND h, int k, int code, int id, bool repeat) {
  static int held = -1;
  if (k == held) {
    if (repeat) return true;
    held = -1;
  }
  if (!hint.owner) return false;
  const bool open = id == keys::Suggest;
  const bool list = hint.count && hint.expanded;
  const bool step = list && (code == VK_UP || code == VK_DOWN);
  const bool accept = hint.count && code == (list ? VK_TAB : VK_RIGHT);
  const bool cancel = hint.count && code == VK_ESCAPE;
  if (!open && !step && !accept && !cancel) {
    if (!pendingChar(k, code)) reset(h);
    return false;
  }
  if (!live(h, open)) { reset(h); return false; }
  if (!step) held = k;
  if (open || step) {
    hint.expanded = true;
    hint.index = open ? 0 : (hint.index + (code == VK_UP ? hint.count - 1 : 1)) % hint.count;
    redrawSuggestions(h, true);
  } else {
    if (accept && !repeat) vp_suggest_accept(cur(), hint.index);
    reset(h);
  }
  return true;
}
} // namespace suggest_ui
