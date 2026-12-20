// Non-interactive geometry test: a Shift-drop over the monitor must not
// prepare a paste or an upload in the terminal behind it.
#define VULPORYN_FILES_OVERLAY
#include "window_state.h"
#include <cassert>
#include <cstdio>
struct Tab {};
bool tabInputLocked(const Tab*) {return false;}
extern "C" bool stopped(Tab*) {return false;}
extern "C" bool manual_available(const Tab*) {return false;}
int files_height(const Tab*) {return 0;}
#include "monitor_ui.inl"
extern "C" void vp_monitor_close(void*) {assert(false);}
static void layout(HWND) {assert(false);}
int main() {
  Tab leftTab, rightTab;
  tabs.push_back({&leftTab,true});
  auto &page=tabs.front();
  page.host[0].address=L"test@fixture";
  W=900;H=520;
  assert(files::target({600,510},true)==&leftTab);
  monitor_ui::panes[&leftTab]=std::make_unique<monitor_ui::Pane>();
  assert(files::target({600,510},true)==nullptr);
  assert(files::target({600,460},false)==&leftTab);
  monitor_ui::get(&leftTab)->details=true;
  assert(files::target({850,230},false)==nullptr);
  assert(files::target({600,230},false)==&leftTab);
  page.other=&rightTab;
  assert(files::target({820,499},true)==&rightTab);
  assert(files::target({140,499},true)==nullptr);
  assert(files::target({140,99},true)==&leftTab);
  puts("PASS monitor excluded from terminal drops: strip, rail, narrow split, unaffected sibling");
  diffdock::anchor=&rightTab;
  for(bool viewer:{false,true})for(bool stacked:{false,true}){
    diffdock::reading=viewer;page.bottom=stacked;
    auto bottom=pageBottom(page);
    assert(bottom < H && bottom > barHeight);
    assert(files::target({820,499},true)==nullptr);
    assert(files::target({140,499},false)==nullptr);
    assert(files::target({820,LONG(bottom-5)},true)==&rightTab);
    auto available=rawArea(page,true);
    assert(std::abs(available.y+available.h-bottom)<1);
    assert(!onDivider(page,450,499));
  }
  page.bottom=false;diffdock::anchor=nullptr;diffdock::reading=false;
  assert(files::target({820,499},true)==&rightTab);
  puts("PASS comparison dock excluded in both split directions; close restores area");
  // Render the actual GDI strip offscreen. With all other fields identical,
  // changing only uptime must alter pixels, even in the 360px layout.
  auto m=monitor_ui::get(&leftTab);
  m->details=false; m->height=60; m->width=360;
  m->history.push_back({1,30,1024,2048,false});
  m->sample={30,4,8000,2000,10000,5800,1048576,524288,86400};
  HDC dc=CreateCompatibleDC(nullptr);
  BITMAPINFO info{}; auto &head=info.bmiHeader;
  head.biSize=sizeof(head);head.biWidth=m->width;head.biHeight=-m->height;
  head.biPlanes=1;head.biBitCount=32;
  void *bits=nullptr;
  auto bitmap=CreateDIBSection(dc,&info,DIB_RGB_COLORS,&bits,nullptr,0);
  assert(bits && bitmap);
  auto old=SelectObject(dc,bitmap);auto font=monitor_ui::font();auto oldFont=SelectObject(dc,font);
  SetBkMode(dc,TRANSPARENT);
  auto frame=[&](){m->paint(dc);GdiFlush();auto data=static_cast<DWORD*>(bits);return std::vector<DWORD>(data,data+m->width*m->height);};
  auto before=frame();m->sample[monitor_ui::Uptime]=3600;
  bool changed=before!=frame();
  SelectObject(dc,oldFont);DeleteObject(font);SelectObject(dc,old);DeleteObject(bitmap);DeleteDC(dc);
  if (!changed) {puts("FAIL narrow strip omits uptime");return 2;}
  puts("PASS narrow strip shows uptime");
}
