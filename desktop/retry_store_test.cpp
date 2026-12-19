// Console-only test. Compile standalone with MSVC /std:c++17 /utf-8 /EHsc /MT /O2 /Gy
// /link /OPT:REF advapi32.lib user32.lib comctl32.lib gdi32.lib dwmapi.lib comdlg32.lib uxtheme.lib
#include "ssh_ui.cpp"
#include <cstdio>

// Synthetic address validation only. Never inspect a key or open a connection.
extern "C" bool ssh_valid(const wchar_t* addr,int auth,const wchar_t* key){
    return (auth==0 || auth==1) && !*key && Str(addr)==L"test@host.invalid";
}
extern "C" bool ssh_open(HWND,const wchar_t*,const wchar_t*,int,const wchar_t*,unsigned,bool){
    ExitProcess(3);
}
namespace { namespace ssh_import {
extern "C" unsigned vp_ssh_import(const char*,size_t,const Saved*,size_t,void*,Emit){ExitProcess(4);}
}}
#define CHECK(x) do { if(!(x)){std::fprintf(stderr,"FAIL %d: %s\n",__LINE__,#x);return 1;} } while(false)

bool replaceBook(const Str& file,const Str& bytes){
    HANDLE f=CreateFileW(file.c_str(),GENERIC_WRITE,0,nullptr,CREATE_ALWAYS,FILE_ATTRIBUTE_NORMAL,nullptr);
    if(f==INVALID_HANDLE_VALUE) return false;
    DWORD n=0, size=DWORD(bytes.size()*sizeof(wchar_t));
    bool ok=WriteFile(f,bytes.data(),size,&n,nullptr) && n==size;
    CloseHandle(f);
    return ok;
}

int main(){
    // Refuse to use an existing directory, including the actual manager's directory.
    Str dir=dataPath(L"retry-test",false);
    CHECK(GetEnvironmentVariableW(L"VULPORYN_TEST_DIR",nullptr,0)>1 && !dir.empty());
    CHECK(CreateDirectoryW(dir.c_str(),nullptr));
    CHECK(SetEnvironmentVariableW(L"VULPORYN_TEST_DIR",dir.c_str()));
    static_assert(Retry==211 && Remove==210 && Swatch==220);
    UI uiTest;
    for(bool wide:{false,true}){
        uiTest.wide=wide;
        uiTest.withKey=false;
        int compact=uiTest.footerY();
        uiTest.withKey=true;
        CHECK(uiTest.retryY()>UI::firstRow+4*UI::pitch+UI::rowHeight);
        CHECK(uiTest.retryY()+UI::retryHeight<uiTest.optionsY());
        CHECK(uiTest.footerY()>compact && uiTest.footerY()+32+UI::margin<454*.8);
    }
    std::puts("PASS editor A/B geometry and IDs");
    Store db;
    db.readable=db.load();
    CHECK(db.readable && db.items.empty());
    Profile p{L"Тест",L"test@host.invalid",L"Lab",dir+L"\\synthetic",2,3,true};
    CHECK(replaceBook(p.key,L"not a key"));
    auto id=spaces::identity(p.name,p.address,p.auth,p.key);
    CHECK(id.size()==64 && db.commit({p},1));
    auto v1=db.snapshot;
    CHECK(v1.substr(0,4)==L"VSH1");
    Store legacy;
    legacy.readable=legacy.load();
    CHECK(legacy.readable && legacy.commit(legacy.items,legacy.preferred) && legacy.snapshot==v1);
    CHECK(spaces::retryToken(id).empty());
    std::puts("PASS VSH1 byte round-trip");

    auto v2=v1;
    v2[3]=L'2';
    Str nonce=L"0123456789abcdef0123456789abcdef";
    v2+=wchar_t(96); v2+=nonce+id;
    CHECK(replaceBook(db.file,v2));
    Store restored;
    restored.readable=restored.load();
    CHECK(restored.readable && restored.items.size()==1 && restored.preferred==1);
    CHECK(restored.commit(restored.items,1) && restored.snapshot==v2);
    auto stamped=spaces::retryToken(id);
    CHECK(stamped.size()>32 && stamped.substr(0,32)==nonce && spaces::retryToken({}).empty());
    CHECK(spaces::retryToken(spaces::identity(p.name,p.address,p.auth,p.key+L"2")).empty());
    std::vector<spaces::Profile> refs{{id,p.name}};
    CHECK(spaces::resolve(refs) && refs[0].address==p.address && refs[0].auth==2 && refs[0].key==p.key);
    CHECK(!legacy.commit(legacy.items,0) && spaces::retryToken(id)==stamped);
    std::puts("PASS VSH2 consent round-trip, workspace resolution, stale writer");
    // A changed identity must not inherit the previous opt-in even if the
    // record still carries syntactically valid consent bytes.
    for(auto offset:{size_t(5),v2.find(p.name),v2.find(p.address),v2.find(p.key),v2.size()-1}){
        auto bytes=v2;
        bytes.at(offset)^=1;
        CHECK(replaceBook(db.file,bytes));
        Store changed;
        CHECK(!changed.load() || changed.items[0].consent.empty());
    }
    auto malformed=v2;
    malformed.at(v2.find(p.group))=wchar_t(0xd800);
    CHECK(replaceBook(db.file,malformed) && spaces::retryToken(id).empty());
    CHECK(replaceBook(db.file,v2+v2.substr(5)) && spaces::retryToken(id).empty());
    auto zeros=v2;
    zeros.replace(zeros.size()-96,32,32,L'0');
    CHECK(replaceBook(db.file,zeros) && spaces::retryToken(id).empty());
    auto bad=v2; bad[bad.size()-96]=L'z';
    for(const auto& bytes:{bad,v2.substr(0,v2.size()-1),v2+L"x"}){
        CHECK(replaceBook(db.file,bytes));
        Store broken;
        CHECK(!broken.load() && spaces::retryToken(id).empty());
    }
    CHECK(replaceBook(db.file,v2+v1.substr(5)+wchar_t(0)));
    Store duplicate;
    duplicate.readable=duplicate.load();
    CHECK(duplicate.readable && duplicate.items.size()==2 && duplicate.items[0].consent.empty());
    CHECK(spaces::retryToken(id).empty());
    CHECK(duplicate.commit({duplicate.items.front()},1) && duplicate.snapshot==v1);
    std::puts("PASS stale, malformed, ambiguous; no revival on duplicate removal");
    Profile enabled=p;
    CHECK(setRetry(enabled,true,nullptr) && duplicate.commit({enabled},1));
    auto first=spaces::retryToken(id);
    CHECK(first.size()>32 && first!=stamped);
    Profile cosmetic=p;
    cosmetic.color=1; cosmetic.group=L"Other"; cosmetic.favorite=false;
    CHECK(setRetry(cosmetic,true,&enabled) && duplicate.commit({cosmetic},0));
    CHECK(spaces::retryToken(id)==first);
    Profile moved=cosmetic;
    moved.key+=L"2";
    CHECK(setRetry(moved,true,&cosmetic) && moved.consent.empty());
    for(int auth:{0,1,3}){
        auto other=p; other.auth=auth;
        CHECK(setRetry(other,true,nullptr) && other.consent.empty());
    }
    CHECK(!duplicate.commit({enabled,p},1));
    Profile off=p;
    CHECK(setRetry(off,false,&cosmetic) && duplicate.commit({off},1));
    CHECK(duplicate.snapshot==v1 && spaces::retryToken(id).empty());
    CHECK(setRetry(enabled,true,nullptr) && duplicate.commit({enabled},1));
    auto second=spaces::retryToken(id);
    CHECK(!second.empty() && second!=first);
    CHECK(duplicate.commit({},1) && spaces::retryToken(id).empty());
    CHECK(duplicate.commit({p},1) && spaces::retryToken(id).empty());
    CHECK(setRetry(enabled,true,nullptr) && duplicate.commit({enabled},1));
    auto third=spaces::retryToken(id);
    CHECK(!third.empty() && third!=second && third!=first);
    Str error;
    CHECK(ssh_import::commit(duplicate,{{L"Imported",p.address,{},true,true}},L"Group",error));
    CHECK(duplicate.items.size()==2 && duplicate.items.back().consent.empty());
    CHECK(spaces::retryToken(id)==third);
    std::puts("PASS opt-in, cosmetic edit, route change, revoke/re-enable, recreate, import");
    CHECK(DeleteFileW(p.key.c_str()) && spaces::retryToken(id).empty());
    CHECK(DeleteFileW(db.file.c_str()) && RemoveDirectoryW(dir.c_str()));
    CHECK(spaces::retryToken(id).empty() && GetFileAttributesW(dir.c_str())==INVALID_FILE_ATTRIBUTES);
    std::puts("PASS missing store: read-only, no consent");
}