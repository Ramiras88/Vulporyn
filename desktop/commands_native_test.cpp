// Build and run in an empty scratch directory only, with assertions enabled.
#define UNICODE
#define NOMINMAX
#include <windows.h>
#include <cassert>
#include <fstream>
#include <iostream>
#include "keys.h"
#ifdef NDEBUG
#error Requires assertions
#endif
#include "commands.h"
static void checkLibrary() {
  using namespace commands;
  namespace fs = std::filesystem;
  const auto path = keys::path().parent_path() / L"commands.v1";
  S err, out;
  std::vector<S> names;
  assert(fields(L"echo {{shell}} {id} {id} {value}", names, err));
  assert((names == std::vector<S>{L"id",L"value"}));
  assert(render(L"echo {{shell}} {id} {id} {value}", {L"web-1",L"4.2"}, out, err));
  assert(out == L"echo {shell} web-1 web-1 4.2");
  for (auto s : {L"", L"  ", L"{", L"echo }", L"{}", L"{x y}", L"{1}", L"{a}{b}{c}",
                 L"x\r", L"x\n", L"x\t", L"x\x1b", L"x\x7f", L"x\x85", L"x\u2028", L"x\u202e", L"x\u200b"})
    assert(!fields(s, names, err));
  for (auto s : {L"a\u034f", L"x\u00a0", L"x\u115f", L"x\ufe0f", L"x\u2800", L"x\u3164", L"x\u3000", L"x\u0600", L"x\U000e0100"})
    if (fields(s,names,err)) {puts("FAIL invisible template character accepted"); std::exit(5);}
  for(auto s : {L"", L"x y", L"$HOME", L"a;echo", L"-o", L"abc&", L"a|b", L"a\n", L"%x%", L"x\x1b"})
    assert(!render(L"echo {a}",{s},out,err) && out.empty());
  assert(!render(L"{a}",{},out,err));
  assert(!render(L"{lines}",{L"abc"},out,err));
  assert(!render(L"{lines}",{L"1234567"},out,err));
  assert(!render(L"{a}",{S(129,L'a')},out,err));
  assert(!render(S(1025,L'x'),{},out,err));
  assert(!render(S(L"echo\0next",9),{},out,err));
  Store x,y;
  assert(x.load(err) && y.load(err) && x.items.size()==7 && !fs::exists(path));
  auto it=x.items.front();
  assert(it.favorite && matches(it,L"лОГИ") && matches(it,L"DoCkEr") && !matches(it,L"nonexistent"));
  assert(fields(it.pattern,names,err) && names.size()==2);
  assert(render(it.pattern,{initial(names[0]),initial(names[1])},out,err));
  assert(out==L"docker logs --tail 50 api");
  assert(render(it.pattern,{L"120",L"sentinel"},out,err));
  auto v=x.items;v[0].title=L"Журнал";v[0].favorite=false;
  assert(x.save(v,err) && !y.save(y.items,err));
  std::ifstream in(path,std::ios::binary);
  std::string bytes((std::istreambuf_iterator<char>(in)),{});in.close();
  assert(bytes.rfind(u8"VPSN1\n0\tDocker\tЖурнал\tdocker logs --tail {lines} {container}\n",0)==0);
  assert(bytes.find("sentinel")==std::string::npos);
  assert(y.load(err) && y.items.front().title==v[0].title && !y.items.front().favorite);
  assert(!x.save(Items(257,it),err));
  v[0].pattern=L"x\nwhoami";assert(!x.save(v,err));
  assert(x.save({},err) && y.load(err) && y.items.empty());
  for(auto bad : {std::string(""),std::string("BAD\n"),std::string("VPSN1\n1\ta\tb\tc"),
                  std::string("VPSN1\n1\ta\tb\t\xff\n"),std::string("VPSN1\n1\ta\tb\t{\n"),std::string(1048577,'x')}) {
    std::ofstream(path,std::ios::binary)<<bad;
    assert(!x.load(err) && !x.save({},err) && fs::file_size(path)==bad.size());
  }
  puts("PASS templates, bounded tokens, Unicode, search, preview, stale save, no persisted values, corrupt files");
}
#include "commands_target.inl"
static void checkRoute(){
  using namespace command_target;
  Route before, during, after;
  assert(before.capture(GetCurrentProcessId()));
  assert(before.matches(GetCurrentProcessId()));
  assert(!before.matches(0));
  wchar_t exe[MAX_PATH]{};
  assert(GetModuleFileNameW(nullptr,exe,MAX_PATH));
  STARTUPINFOW si{};si.cb=sizeof(si);PROCESS_INFORMATION pi{};
  wchar_t args[]=L"commands_native_test.exe child";
  assert(CreateProcessW(exe,args,nullptr,nullptr,FALSE,CREATE_NO_WINDOW | CREATE_SUSPENDED,nullptr,nullptr,&si,&pi));
  bool changed = !before.matches(GetCurrentProcessId());
  bool pinned = during.capture(GetCurrentProcessId()) && during.matches(GetCurrentProcessId());
  ResumeThread(pi.hThread);
  assert(WaitForSingleObject(pi.hProcess,5000)==WAIT_OBJECT_0);
  CloseHandle(pi.hThread);CloseHandle(pi.hProcess);
  assert(changed && pinned);
  assert(!during.matches(GetCurrentProcessId()));
  assert(after.capture(GetCurrentProcessId()));
  assert(after.matches(GetCurrentProcessId()));
  RECT pane{100,100,900,650},work{0,0,1000,700};
  auto upper=place(pane,work,125,155,462,281,8);
  auto lower=place(pane,work,584,614,462,281,8);
  auto split=place({780,300,995,680},work,600,620,462,281,8);
  assert(upper.top>=155 && upper.bottom<=650 && lower.bottom<=584 && lower.top>=100);
  assert(split.right<=1000 && split.left>=0 && split.bottom<=600);
  puts("PASS target identity, changed child, exited child, prompt above/below, narrow split");
}
int main(int argc,char**){
  if(argc>1)return 0;
  checkRoute();
  namespace fs=std::filesystem;
  const auto dir=fs::current_path()/L"commands-fixture";
  assert(fs::create_directory(dir) && SetEnvironmentVariableW(L"VULPORYN_TEST_DIR",dir.c_str()));
  assert(keys::path()==dir/L"keys-v1.bin");
  const int binding=keys::CH+'B';
  if(keys::find(binding)!=45){puts("FAIL missing Ctrl+Shift+B");return 2;}
  auto old=keys::defaults();old[keys::Clone]=binding;
  std::ofstream(keys::path(),std::ios::binary).write((const char*)old.data(),45*sizeof(int));
  keys::load();assert(keys::current[45]==0 && keys::find(binding)==keys::Clone);
  puts("PASS legacy 45-key file retains user shortcut");
  checkLibrary();
}
