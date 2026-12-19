// cl /std:c++17 /EHsc /utf-8 keys_native_test.cpp ; disposable scratch only.
#define NOMINMAX
#define UNICODE
#include <windows.h>
#include <cassert>
#include <cstdio>
#include <filesystem>
#include <fstream>
static bool held[256];
static SHORT fixtureKey(int vk) { return held[vk] ? SHORT(0x8000) : 0; }
#define GetKeyState fixtureKey
#include "keys.h"
#undef GetKeyState
#include "window_state.h"
// Only the editor, rendering sink and process/focus checks are substituted.
// Exercise the real key policy without a window, console, PTY or clipboard.
struct Tab {};
static bool enabled, focused = true, rootOnly = true, exited;
static unsigned countMatches, typedCalls, resets;
static int accepted = -1;
static std::vector<Cell> image;
static std::wstring painted;
extern "C" bool stopped(Tab *) { return exited; }
extern "C" const Cell *cells(Tab *, size_t *n) { *n = image.size(); return image.data(); }
extern "C" bool vp_suggest_enabled() { return enabled; }
extern "C" void vp_suggest_reset(Tab *) { ++resets; }
extern "C" void vp_suggest_typed(Tab *, unsigned) { ++typedCalls; }
extern "C" unsigned vp_suggest_count(Tab *) { return countMatches; }
extern "C" const wchar_t *vp_suggest_text(Tab *, unsigned i, unsigned field) {
  static std::wstring scratch;
  scratch = field == 2 ? L"Hint" : field == 1 ? L"t status" : i ? L"git show" : L"git status";
  return scratch.c_str();
}
extern "C" bool vp_suggest_accept(Tab *, unsigned index) { accepted = int(index); return true; }
bool tabInputLocked(const Tab *p) { return tabs.empty() || cur() != p || tabs[active].viewOnly; }
static bool editorFocused(HWND, bool) { return focused && !tabs.empty() && !tabs[active].viewOnly; }
static bool singleShell(Tab *) { return rootOnly; }
static void redrawSuggestions(HWND, bool) {}
static void text(float, float, const wchar_t *s, unsigned, IDWriteTextFormat *, float) { painted += s; }
static void box(float, float, float, float, unsigned, float = 0) {}
#include "suggest_ui.inl"
static bool checkPlacement() {
  using namespace suggest_ui;
  Area pane{410, 250, 170, 190};
  std::vector<Cell> grid(pane.nx() * pane.ny(), Cell{' ', 0, bg, 0});
  Frame f;
  auto live = [&] { return locate(pane, grid.data(), grid.size(), f); };
  if (live()) return false;
  grid.back().flags = 1;
  if (!live() || f.room != 1) return false;
  auto popup = place(pane, f, 12, 9, 0);
  if (popup.rows != 5 || popup.first != 5 || popup.y + popup.h > f.y ||
      popup.y < pane.y || popup.x < pane.x || popup.x + popup.w > pane.x + pane.w) return false;
  grid.back().flags = 0;
  grid.front().flags = 1;
  grid[1].ch = 'x';
  if (live()) return false; // never overlay shell output to the right
  grid[1].ch = ' ';
  grid.back().flags = 2;
  if (live()) return false;
  grid.back().flags = 0;
  if (!live() || f.room != pane.nx()) return false;
  popup = place(pane, f, 2, 0, 0);
  if (popup.rows != 2 || popup.y < f.y + ch || popup.y + popup.h > pane.y + pane.h) return false;
  pane.h = 56;
  return !place(pane, f, 3, 0, 0).rows;
}

static bool checkDispatch() {
  Tab tab;
  tabs.push_back({&tab, false});
  auto pane = area(tabs[0], false);
  image.assign(pane.nx() * pane.ny(), Cell{' ', 0, bg, 0});
  image[8].flags = 1;
  auto input = [](unsigned c) { suggest_ui::typed(nullptr, c); };
  auto draw = [&] {
    painted.clear();
    suggest_ui::paint(nullptr, &tab, pane, image.data(), image.size());
  };
  auto key = [](int code, bool repeat = false) {
    return suggest_ui::keyDown(nullptr, code & 255, code, keys::find(code), repeat);
  };
  const int list = keys::C + VK_SPACE;
  input('g');
  if (typedCalls || key(list) || key(VK_RIGHT) || key(VK_TAB)) return false;
  enabled = true;
  input('g');
  for (int vk : {int('I'), VK_SPACE, VK_CONTROL, VK_LCONTROL, VK_RCONTROL, VK_SHIFT, VK_LSHIFT, VK_RSHIFT,
                 VK_OEM_MINUS, VK_BACK})
    if (key(vk) || resets) return false;
  if (key(keys::C | VK_CONTROL) || key(keys::H | VK_SHIFT) || resets) return false;
  input('i'); draw();
  if (!painted.empty() || key(list) || key(VK_TAB)) return false;
  countMatches = 2;
  input('g'); input('i');
  if (key(VK_RIGHT)) return false; // no painted suffix yet
  input('g'); input('i'); draw();
  if (painted != L"t status" || key(VK_TAB) || key(VK_RIGHT)) return false;
  image[8].flags = 0;
  image.back().flags = 1;
  input('i'); draw();
  if (!painted.empty() || key(VK_RIGHT)) return false; // no hidden tail
  image.back().flags = 0;
  image[8].flags = 1;
  input('i'); draw();
  if (!key(VK_RIGHT) || accepted != 0) return false;
  accepted = -1;
  input('g'); input('i'); draw();
  if (!key(list)) return false;
  draw();
  if (painted.find(L"git show") == painted.npos || painted.find(L"Hint") == painted.npos || !key(VK_DOWN)) return false;
  draw();
  if (!key(VK_TAB) || accepted != 1 || !key(VK_TAB, true) || key(VK_TAB)) return false;
  accepted = -1;
  input('i'); draw();
  if (!key(VK_ESCAPE) || key(VK_RIGHT) || accepted != -1) return false;
  input('i'); draw();
  if (!key(list)) return false;
  draw();
  if (!key(VK_ESCAPE) || key(VK_TAB) || accepted != -1) return false;
  input('i'); draw(); rootOnly = false;
  if (key(list) || accepted != -1) return false;
  rootOnly = true;
  input('i'); draw(); image[9].ch = 'x';
  if (key(VK_RIGHT) || accepted != -1) return false;
  image[9].ch = ' ';
  input('i'); draw(); focused = false;
  if (key(VK_RIGHT) || accepted != -1) return false;
  focused = true;
  auto before = typedCalls;
  input(27); input(13); input(0x410);
  tabs[0].viewOnly = true; input('a'); tabs[0].viewOnly = false;
  tabs[0].suggestionsOff = true; input('a'); tabs[0].suggestionsOff = false;
  exited = true; input('a'); exited = false;
  if (typedCalls != before) return false;
  input(8); input(' '); input('~');
  if (typedCalls != before + 3) return false;
  countMatches = 8; draw();
  if (!key(list)) return false;
  draw();
  auto popup = suggest_ui::hint.popup;
  const float x = popup.x + 12, y = popup.y + 12;
  if (suggest_ui::pointer(nullptr, x, popup.y - 1, -120) ||
      !suggest_ui::pointer(nullptr, x, y, -120)) return false;
  draw();
  if (suggest_ui::hint.popup.first != 1 || !suggest_ui::pointer(nullptr, x, y, 0) || accepted != 1) return false;
  input('i'); draw();
  if (key(keys::C | 'V') || key(VK_RIGHT)) return false;
  input('i'); draw();
  if (key(VK_LEFT) || key(VK_RIGHT)) return false;
  input('i'); draw();
  if (!key(list)) return false;
  draw();
  if (!key(VK_UP)) return false;
  draw();
  return suggest_ui::hint.popup.first == 3 && key(VK_TAB) && accepted == 7;
}

int main() {
  using namespace keys;
  // Never read or replace an existing bindings file, not even a test profile.
  auto root = std::filesystem::current_path() / L"keys-disposable";
  if (!std::filesystem::create_directory(root) ||
      !SetEnvironmentVariableW(L"VULPORYN_TEST_DIR", root.c_str()) ||
      path() != root / L"keys-v1.bin") return 1;
  MSG m{};
  m.message = WM_KEYDOWN;
  held[VK_CONTROL] = held[VK_SHIFT] = true;
  m.wParam = VK_OEM_COMMA;
  if (find(chord(m)) != Settings) return 2;
  m.wParam = 'T';
  if (find(chord(m)) != Power) return 3;
  m.wParam = 'B';
  if (find(chord(m)) != Commands) return 13;
  static_assert(FixLayout == 46 && Suggest == 47 && Count == 48);
  m.wParam = VK_SPACE;
  held[VK_SHIFT] = false;
  if (find(chord(m)) != Suggest || label(chord(m)) != L"Ctrl+Space") {
    puts("FAIL missing Ctrl+Space at index 47");
    return 20;
  }
  held[VK_SHIFT] = true;
  m.wParam = 'Y';
  if (find(chord(m)) != FixLayout || label(chord(m)) != L"Ctrl+Shift+Y") {
    puts("FAIL missing physical Ctrl+Shift+Y at index 46");
    return 14;
  }
  held[VK_SHIFT] = false;
  if (find(chord(m)) != -1) return 15; // Plain Ctrl+Y still belongs to the PTY.
  held[VK_SHIFT] = true;
  m.wParam = 'T';
  row = Clone; recording = true;
  change(chord(m));
  if (!recording || note.find(items[Power].name) == S::npos || std::filesystem::exists(path())) return 4;
  held[VK_SHIFT] = false;
  held[VK_RMENU] = held[VK_MENU] = true;
  m.wParam = 'V';
  if (find(chord(m)) != -1) return 5;
  held[VK_RMENU] = false;
  if (find(chord(m)) != QuickPaste) return 6;
  held[VK_MENU] = false;
  m.wParam = 'X';
  change(chord(m));
  if (recording || find(C+'X') != Clone) return 7;
  current = defaults(); load();
  if (find(C+'X') != Clone || find(CH+'K') >= 0) return 8;
  puts("PASS conflict owner, unchanged duplicate, AltGr, Ctrl+Shift+comma/T, persisted remap");
  if (note.find(L"Ctrl+X") == S::npos || note.find(L"терминал") == S::npos) return 9;
  change(VK_F8);
  if (note.find(L"F8") == S::npos || note.find(L"терминал") == S::npos) return 10;
  row = CopySel; change(VK_F7);
  if (note.find(L"терминал") != S::npos) return 11;
  row = EditProfile; change(VK_F6);
  if (note.find(L"терминал") != S::npos) return 12;
  puts("PASS terminal conflict hints including conditional and SSH-only exceptions");
  for (int count : {38, 40, 41, 44, 45, 46}) {
    for (bool collision : {false, true}) {
      auto expected = defaults();
      expected[Clone] = collision ? CH + 'Y' : VK_F7;
      expected[Copy] = 0;
      if (count == 46) expected[Commands] = VK_F8;
      if (collision) expected[FixLayout] = 0;
      if (!std::ofstream(path(), std::ios::binary).write(
              reinterpret_cast<const char *>(expected.data()), count * sizeof(int))) return 16;
      current = {};
      load();
      if (current != expected || std::filesystem::file_size(path()) != count * sizeof(int)) {
        printf("FAIL legacy %d, collision=%d\n", count, collision);
        return 17;
      }
    }
  }
  row = FixLayout;
  change(VK_F9);
  current = defaults(); load();
  if (find(VK_F9) != FixLayout || find(CH + 'Y') != Clone || find(VK_F8) != Commands) return 18;
  change(0);
  current = defaults(); load();
  if (current[FixLayout] || find(CH + 'Y') != Clone) return 19;
  puts("PASS Ctrl+Shift+Y, plain Ctrl+Y, legacy 38/40/41/44/45/46, conflicts, remap and disable");
  for (int count : {38, 40, 41, 44, 45, 46, 47}) {
    for (bool collision : {false, true}) {
      auto expected = defaults();
      expected[Copy] = 0;
      if (count == 47) expected[FixLayout] = VK_F9;
      expected[Clone] = collision ? C + VK_SPACE : VK_F7;
      if (collision) expected[Suggest] = 0;
      if (!std::ofstream(path(), std::ios::binary).write(
              reinterpret_cast<const char *>(expected.data()), count * sizeof(int))) return 21;
      current = {};
      load();
      if (current != expected || std::filesystem::file_size(path()) != count * sizeof(int)) {
        printf("FAIL Ctrl+Space migration from %d, collision=%d\n", count, collision);
        return 22;
      }
    }
  }
  row = Suggest;
  change(VK_F8);
  current = defaults(); load();
  if (find(VK_F8) != Suggest || find(C + VK_SPACE) != Clone || find(VK_F9) != FixLayout) return 23;
  change(0);
  current = defaults(); load();
  if (current[Suggest] || find(C + VK_SPACE) != Clone) return 24;
  puts("PASS Ctrl+Space, legacy through 47, override collisions, remap and disable");
  if (!checkPlacement()) { puts("FAIL suggestion caret and pane placement"); return 25; }
  puts("PASS suggestion caret, occupied and selected cells, bottom row, narrow split, scroll");
  current = defaults();
  if (!checkDispatch()) { puts("FAIL suggestion dispatch"); return 26; }
  puts("PASS ghost and list dispatch, ordinary Tab, Escape, stale, focus, lock, input policy");
  return 0;
}
