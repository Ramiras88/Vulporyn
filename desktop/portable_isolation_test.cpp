// Portable-only transient state. No shell, GUI or real user files.
#define VP_PORTABLE 1
#include "window_state.h"
#include "commands.h"
#include "workspaces.h"
#include "files_ui.h"
#include <cassert>
namespace portable { bool active() noexcept {return true;} }
namespace spaces {Text path(bool){return {};}}
extern "C" const wchar_t* directory_hint(Tab*,bool);
static void layout(HWND){assert(false);}
#include "workspaces.inl"
int main(){
  std::wstring err;
  commands::Store a,b;
  assert(keys::path().empty());
  assert(a.load(err) && b.load(err));
  auto rows=a.items;rows.at(0).title=L"Ephemeral";
  assert(a.save(rows,err) && !b.save(b.items,err));
  assert(b.load(err) && b.items[0].title==L"Ephemeral");
  spaces::Model x,y;
  assert(spaces::load(x,err) && spaces::load(y,err));
  assert(spaces::setWide(x,true,err) && !spaces::setWide(y,true,err));
  assert(spaces::load(y,err) && y.wide);
  puts("PASS portable commands and workspace isolated, session-only, stale edits rejected");
}
