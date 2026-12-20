// Build as a standalone probe. Run in a disposable, empty non-input desktop fixture.
#define UNICODE
#define NOMINMAX
#include "portable.h"
#include <cassert>
#include <fstream>
#include <filesystem>
namespace fs=std::filesystem;
const std::string fixture=u8"VPD1\t1\t1\t2\t0\nH\tТест\tops@example.invalid\tQA\t2\t1\t2\tapi\nK\tssh\tF9\n";
const std::wstring pass=L"  тест 🐾 fixture  ";
bool portable_validate(const std::string& data){return data==fixture || data==fixture+"K\tclone\tF8\n";}
std::string readBlob(const fs::path& dir){std::ifstream f(dir/L"vulporyn.vp1",std::ios::binary);return {std::istreambuf_iterator<char>(f),{}};}
int main(){
    wchar_t buf[4096]{}; DWORD len=GetEnvironmentVariableW(L"VULPORYN_TEST_DIR",buf,4096);
    assert(len && len<4096 && fs::path(buf).is_absolute());
    auto base=fs::path(buf).make_preferred()/L"vp61-check";assert(fs::create_directory(base));
    std::wstring error;
    auto dir=base/L"Папка 1",plain=base/L"plain";
    assert(!portable::active());
    assert(!portable::create(base.wstring()+L"\\..\\unsafe",fixture,L"",error));
    assert(!portable::create(dir.wstring(),fixture,L"123",error));
    assert(!portable::create(dir.wstring(),"bad",pass,error));
    if(!portable::create(dir.wstring(),fixture,pass,error)){
        auto code=GetLastError();fprintf(stderr,"create error Win32=%lu stage=%04x\n",code,unsigned(error[0]));return 1;
    }
    assert(!portable::create(dir.wstring(),fixture,L"",error));
    assert(!portable::create(base.wstring(),fixture,L"",error));
    auto raw=readBlob(dir);assert(raw.size()==fixture.size()+48 && raw.substr(0,4)=="VPE1" && raw.find("example.invalid")==std::string::npos);
    assert(portable::create(plain.wstring(),fixture,L"",error) && readBlob(plain).substr(36)==fixture);
    assert(!portable::attach(plain.wstring(),pass,error));
    assert(!portable::attach(dir.wstring(),L"",error));
    assert(!portable::attach(dir.wstring(),pass+L"!",error));
    assert(!portable::active() && raw==readBlob(dir));
    auto other=base.parent_path()/L"from-linux";
    if(fs::exists(other))dir=other;
    assert(portable::attach(dir.wstring(),pass,error));
    assert(portable::active() && portable::payload()==fixture);
    assert(!portable::persist("bad"));
    auto newdata=fixture+"K\tclone\tF8\n";
    assert(portable::persist(newdata));assert(portable::payload()==newdata);
    auto next=readBlob(dir);assert(next.substr(0,4)=="VPE1" && next.find("example.invalid")==std::string::npos && next!=raw);
    assert(std::distance(fs::directory_iterator(dir),fs::directory_iterator())==1);
    fs::rename(dir,base/L"moved");assert(fs::create_directory(dir));
    fs::copy_file(base/L"moved"/L"vulporyn.vp1",dir/L"vulporyn.vp1");
    assert(!portable::persist(fixture) && next==readBlob(dir) && portable::payload()==newdata);
    fs::rename(dir,base/L"swapped");fs::rename(base/L"moved",dir);
    std::ofstream(dir/L"vulporyn.vp1",std::ios::binary)<<"changed";
    assert(!portable::persist(fixture) && readBlob(dir)=="changed");
    puts("PASS Windows portable: encrypted, plain, password refusal, metadata gate, save, stale and swapped directory, conflicting writer");
}
