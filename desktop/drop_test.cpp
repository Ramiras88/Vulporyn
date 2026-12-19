// Test Explorer's COM data object against the production drop handler in a private window.
// Build standalone with cl /std:c++17 /EHsc /utf-8 /Gy /O2 drop_test.cpp /link /OPT:REF user32.lib shell32.lib ole32.lib uuid.lib
#include "window_state.h"
#include <shlguid.h>
#include <cassert>
#include <cstdio>
#include <fstream>
struct Tab { bool done=false; } localTab, remoteA, remoteB;
static const Tab* locked=nullptr;
bool tabInputLocked(const Tab* t){return !t || t==locked;}
static const Tab* called=nullptr;
static std::wstring source;
extern "C" bool stopped(Tab *t){return t->done;}
extern "C" bool manual_available(const Tab*){return false;}
extern "C" bool prepare_upload(const Tab *tab,HWND,const wchar_t* const* paths,int count){assert(count==1);called=tab;source=paths[0];return true;}
extern "C" void send_text(Tab*,const wchar_t*,size_t,bool){assert(false&&"dragging a folder sent terminal input");}
int wmain(int argc,wchar_t**argv){
 assert(argc==2);assert(SUCCEEDED(OleInitialize(nullptr)));
 // 0.0.8 stores 38 bindings. Existing custom shortcuts must win over new defaults.
 assert(SetEnvironmentVariableW(L"VULPORYN_TEST_DIR",argv[1]));
 auto legacy=keys::defaults();legacy[keys::Left]=keys::A+'V';
 auto config=keys::path();assert(!std::filesystem::exists(config));
 {std::ofstream f(config,std::ios::binary);f.write(reinterpret_cast<const char*>(legacy.data()),keys::Upload*sizeof(int));assert(f.good());}
 keys::load();assert(keys::current[keys::Left]==keys::A+'V'&&keys::current[keys::FilePaste]==0&&keys::current[keys::Upload]==keys::CH+'U');
 assert(std::filesystem::remove(config));puts("PASS legacy key map, preserved user override, conflict disabled");
 legacy=keys::defaults();legacy[keys::Left]=keys::CH+'F';legacy[keys::Upload]=keys::CH+'M';
 {std::ofstream f(config,std::ios::binary);f.write(reinterpret_cast<const char*>(legacy.data()),keys::Browser*sizeof(int));assert(f.good());}
 keys::load();assert(keys::current[keys::Left]==keys::CH+'F'&&keys::current[keys::Browser]==0&&keys::current[keys::Upload]==keys::CH+'M');
 assert(std::filesystem::remove(config));puts("PASS 0.0.10 binding priority over SFTP browser");
 legacy=keys::defaults();legacy[keys::Left]=keys::CH+'G';
 {std::ofstream f(config,std::ios::binary);f.write(reinterpret_cast<const char*>(legacy.data()),41*sizeof(int));assert(f.good());}
 keys::load();assert(keys::current[keys::Left]==keys::CH+'G' && keys::current[keys::Dual]==0);
 assert(keys::find(keys::C+keys::A+'C')==keys::QuickCopy && keys::find(keys::C+keys::A+'V')==keys::QuickPaste);
 assert(std::filesystem::remove(config));puts("PASS 0.0.18: older hotkey wins, unclaimed quick keys available");
 HWND h=CreateWindowW(L"STATIC",L"Private destination",WS_POPUP,40,40,900,520,nullptr,nullptr,GetModuleHandleW(nullptr),nullptr);assert(h);
 W=900;H=520;scale=1;
 files::attach(h);assert(files::registered);
 ComPtr<IShellItem> item;assert(SUCCEEDED(SHCreateItemFromParsingName(argv[1],nullptr,IID_PPV_ARGS(item.GetAddressOf()))));
 ComPtr<IDataObject> data;assert(SUCCEEDED(item->BindToHandler(nullptr,BHID_DataObject,IID_PPV_ARGS(data.GetAddressOf()))));
 auto d=new files::Destination(h);
 auto point=[&](int x,int y){POINT p{x,y};ClientToScreen(h,&p);return POINTL{p.x,p.y};};
 auto drag=[&](int x,int y,Tab* expected,bool change=false){auto pt=point(x,y);DWORD effect=DROPEFFECT_COPY|DROPEFFECT_MOVE;called=nullptr;
 assert(d->DragEnter(data.Get(),0,pt,&effect)==S_OK);assert(files::hover==expected);assert(effect==(expected?DROPEFFECT_COPY:DROPEFFECT_NONE));
 if(change)tabs[0].other=&remoteA;
 assert(d->Drop(data.Get(),0,pt,&effect)==S_OK);assert(files::hover==nullptr);assert(called==(change?nullptr:expected));
 if(called){assert(effect==DROPEFFECT_COPY);assert(source==argv[1]);}else assert(effect==DROPEFFECT_NONE);
 };
 tabs.push_back({&localTab,true});auto& p=tabs[0];drag(150,150,nullptr);p.other=&remoteB;p.host[1].address=L"test@loopback";p.second=false;
 drag(120,150,nullptr);drag(600,150,&remoteB);drag(450,150,nullptr);drag(680,16,nullptr);
 locked=&remoteB;drag(600,150,nullptr);locked=nullptr;
 remoteB.done=true;drag(600,150,nullptr);remoteB.done=false;p.host[0]=p.host[1];p.p=&remoteA;p.second=true;
 drag(55,150,&remoteA);p.bottom=true;drag(800,120,&remoteA);drag(170,420,&remoteB);drag(160,420,&remoteB,true);
 DWORD effect=DROPEFFECT_MOVE;assert(d->DragEnter(data.Get(),0,point(22,99),&effect)==S_OK&&effect==DROPEFFECT_NONE);d->DragLeave();
 d->Release();data.Reset();item.Reset();files::detach(h);DestroyWindow(h);OleUninitialize();
 puts("PASS COM shell folder, drop routing, inactive target, both axes, dead/changed target, copy only, no terminal input");
}
