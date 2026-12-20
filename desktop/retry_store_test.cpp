// Console-only test. Compile standalone with MSVC /std:c++17 /utf-8 /EHsc /MT /O2 /Gy
// /link /OPT:REF advapi32.lib user32.lib comctl32.lib gdi32.lib dwmapi.lib comdlg32.lib uxtheme.lib
#include "ssh_ui.cpp"
#include <cstdio>

std::vector<std::wstring> ssh_live_profiles(){return {};}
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
    static_assert(Recent==130 && ProfileEnv==213 && Note==214 && Guard==215);
    CHECK(editorNote(L"  first\n🌍\n")==L"  first\r\n🌍\r\n");
    CHECK(storedNote(L"  first\r\n🌍\r\n")==L"  first\n🌍\n");
    Profile boundary;boundary.note=Str(510,L'x')+L"🌍";
    CHECK(catalogOK(boundary));boundary.note+=L"!";CHECK(!catalogOK(boundary));
    boundary.note=storedNote(L"\r");CHECK(!catalogOK(boundary));
    UI uiTest;
    for(bool wide:{false,true}){
        uiTest.wide=wide;
        uiTest.withKey=false;
        int compact=uiTest.footerY();
        uiTest.withKey=true;
        uiTest.production=true;
        CHECK(uiTest.noteY()>=uiTest.retryY()+UI::retryHeight && uiTest.guardY()>=uiTest.noteY()+UI::noteHeight);
        CHECK(uiTest.optionsY()>=uiTest.guardY()+UI::retryHeight);
        CHECK(uiTest.retryY()>UI::firstRow+4*UI::pitch+UI::rowHeight);
        CHECK(uiTest.retryY()+UI::retryHeight<uiTest.optionsY());
        CHECK(uiTest.footerY()>compact && uiTest.footerY()+32+UI::margin<UI::editorWidth*.8);
    }
    std::puts("PASS editor A/B geometry and IDs");
    uiTest.mode=2;
    CHECK(!uiTest.detailed && !uiTest.recentOnly);
    for(int width:{650,770,940}) for(int height:{450,740}) for(bool rail:{false,true}){
        uiTest.width=width;uiTest.height=height;uiTest.left=rail;
        for(bool details:{false,true}){
            uiTest.detailed=details;
            CHECK(uiTest.noteSide()==(details && width-uiTest.listX()>=715));
            CHECK(uiTest.listHeight()>=98 && uiTest.listWidth()>=410);
        }
    }
    CHECK(envValues[4]==0 && envValues[5]==4);
    CHECK(filterPosition({L"alpha",L"beta"},L"beta")==2 && filterPosition({L"alpha"},L"gone")==0);
    std::puts("PASS note LF, guard, details reflow and HOME filters");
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
    auto tagged=restored.items.front();
    tagged.environment=1;
    CHECK(normalizeTags(L"#NGINX, релиз nginx",tagged.tags) && tagged.tags==L"nginx релиз");
    CHECK(restored.commit({tagged},1));
    const auto v3=restored.snapshot;
    Store reopened;
    CHECK(v3.substr(0,4)==L"VSH3" && reopened.load() && reopened.items.size()==1);
    CHECK(reopened.items[0].environment==1 && reopened.items[0].tags==tagged.tags);
    CHECK(spaces::retryToken(id)==stamped && reopened.items[0].consent==nonce+id);
    auto badEnv=v3; badEnv[v2.size()]=4;
    auto badTag=v3; badTag.back()=L'#';
    for(auto& bytes:{badEnv,badTag,v3.substr(0,v3.size()-1)}){
        Store invalid;
        CHECK(replaceBook(db.file,bytes) && !invalid.load() && spaces::retryToken(id).empty());
    }
    CHECK(replaceBook(db.file,v3));
    reopened.readable=true;
    tagged.environment=0;tagged.tags.clear();
    CHECK(reopened.commit({tagged},1) && reopened.snapshot==v2);
    std::puts("PASS VSH3 tags + consent, corrupt record refusal and exact VSH2 restoration");
    // VSH4 appends LF note, PROD guard and decimal epoch to each VSH3 row.
    Str v4=v3;v4[3]=L'4';
    const Str note=L"  🌍\n& echo $HOME  ";
    auto field=[](const Str& s){return wchar_t(s.size())+s;};
    const auto tail=field(note)+wchar_t(1)+field(L"9999999999");
    v4+=tail;
    Store enhanced;
    CHECK(replaceBook(db.file,v4) && (enhanced.readable=enhanced.load(false)));
    CHECK(enhanced.commit(enhanced.items,1) && enhanced.snapshot==v4 && spaces::retryToken(id)==stamped);
    auto home=v4;home[v2.size()]=4;home[v3.size()+1+note.size()]=0;
    auto unsafe=home;unsafe[v3.size()+1+note.size()]=1;
    for(auto raw:{unsafe,v4.substr(0,v4.size()-1),v4+L"x"}){
        Store invalid;CHECK(replaceBook(db.file,raw) && !invalid.load());
    }
    Store house;
    CHECK(replaceBook(db.file,home) && (house.readable=house.load()) && house.commit(house.items,1) && house.snapshot==home);
    for(auto bad:{Str(513,L'x'),Str(511,L'x')+L"🌍",Str(1,0xd800),Str(1,0),Str(L"\r"),Str(L"\t"),Str(L"\x9f"),Str(L"\u202e"),Str(L"\u2069")}){
        auto bytes=v4.substr(0,v3.size())+field(bad)+wchar_t(0)+field(L"0");
        Store invalid;CHECK(replaceBook(db.file,bytes) && !invalid.load());
    }
    std::puts("PASS VSH4 strict note, guard, epoch, HOME and preserved retry token");
    auto flags=[&](const Profile& item){return ssh_catalog_flags(item.name.c_str(),item.address.c_str(),item.auth,item.key.c_str());};
    auto seen=[&](const Profile& item){ssh_catalog_seen(item.name.c_str(),item.address.c_str(),item.auth,item.key.c_str());};
    CHECK(flags(p)==-1); // malformed store must not be interpreted as an unguarded profile
    CHECK(replaceBook(db.file,v4) && flags(p)==3);
    Profile other=p;other.name=L"Home";other.environment=4;other.note=L"private";
    tagged=enhanced.items[0];tagged.recent=0;tagged.guard=false;
    CHECK(enhanced.commit({tagged,other},1) && flags(p)==1 && flags(other)==0);
    tagged.guard=true;
    CHECK(enhanced.commit({tagged,other},1) && flags(p)==3);
    for(int i=0;i<4;++i){
        auto wrong=p;
        if(i==0) wrong.name+=L"!";
        if(i==1) wrong.address+=L":22";
        if(i==2) wrong.auth=0;
        if(i==3) wrong.key+=L"!";
        CHECK(flags(wrong)==0);seen(wrong);
    }
    CHECK((uiTest.db.readable=uiTest.db.load(false)) && uiTest.db.snapshot==enhanced.snapshot);
    ui=&uiTest;ui->editing=0;
    seen(p);
    CHECK(ui->db.items.front().recent>0 && !ui->db.items.back().recent && ui->db.items.back().note==other.note);
    Profile draft=ui->db.items[0];draft.name=L"rename";draft.recent=0;
    CHECK(editedRecent(draft,ui->db.items[0])==ui->db.items[0].recent);
    draft.address+=L":23";CHECK(!editedRecent(draft,ui->db.items[0]));
    CHECK(!enhanced.commit({},0));
    auto edited=ui->db.items;edited[0].note=L"changed";
    CHECK(ui->db.commit(edited,1) && flags(p)==3 && spaces::retryToken(id)==stamped);
    Store competing;
    CHECK((competing.readable=competing.load(false)) && competing.items[0].recent==edited[0].recent);
    edited[0].note=L"newer";CHECK(competing.commit(edited,1));
    seen(other);
    CHECK(!ui->db.commit(ui->db.items,1));ui=nullptr;
    Store finalBook;CHECK(finalBook.load(false) && finalBook.items[0].note==L"newer" && finalBook.items[1].recent);
    finalBook.readable=true;
    auto history=finalBook.items;history[0].recent=1;history[1].recent=2;
    history.push_back(Profile{L"Unused",p.address});
    uiTest.db.items=history;uiTest.recentOnly=true;uiTest.onlyStars=false;
    uiTest.collectRows(L"");CHECK((uiTest.rows==std::vector<int>{1,0}));
    uiTest.env=5;uiTest.collectRows(L"");CHECK((uiTest.rows==std::vector<int>{1}));
    uiTest.env=0;uiTest.collectRows(L"private");CHECK(uiTest.rows.empty());
    CHECK(finalBook.commit(withoutRecent(history),1));
    Store cleared;CHECK(cleared.load() && cleared.items.size()==3 && !cleared.items[0].recent && !cleared.items[1].recent);
    CHECK(cleared.items[1].note==other.note && cleared.items[0].guard && spaces::retryToken(id)==stamped);
    auto ambiguous=other;ambiguous.environment=1;ambiguous.guard=true;ambiguous.note=L"other note";
    CHECK(finalBook.commit({other,ambiguous},1) && flags(other)==3);
    seen(other);
    Store untouched;CHECK(untouched.load(false) && untouched.snapshot==finalBook.snapshot);
    CHECK(untouched.items[0].note==other.note && untouched.items[1].note==ambiguous.note);
    std::puts("PASS recent filtering, order, endpoint reset, private search, clear only times");
    CHECK(replaceBook(db.file,v2));
    std::puts("PASS flags, exact confirmed route, live draft, concurrent edit protection");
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