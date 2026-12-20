// Console-only, same standalone build flags as retry_store_test.cpp. Disposable cwd.
// Exercise the real settings adapter without a filesystem envelope, UI or SSH client.
#define VP_PORTABLE 1
#define UNICODE
#define NOMINMAX
#include <winsock2.h>
#include "portable.h"
#include <cstdio>
#include <fstream>
#ifndef VP_SETTINGS_WITH_STORE
namespace portable {
static std::string bytes;
static bool attached=false, writable=true;
bool active() noexcept{return attached;}
const std::string& payload() noexcept{return bytes;}
bool persist(const std::string& next){
    if(!attached || !writable) return false;
    bytes=next;return true;
}
}
#endif
#include "ssh_ui.cpp"
std::vector<std::wstring> ssh_live_profiles(){return {};}
extern "C" bool ssh_valid(const wchar_t* addr,int auth,const wchar_t* key){
    if(auth || *key) ExitProcess(2);
    return Str(addr)==L"test@host.invalid" || Str(addr)==L"test@HOST.invalid:22" || Str(addr)==L"demo@[::1]:2200" ||
           Str(addr)==L"x@host.invalid" || Str(addr)==L"demo@[0:0:0:0:0:0:0:1]:2200" || Str(addr).find(L"test@box")==0;
}
extern "C" bool ssh_open(HWND,const wchar_t*,const wchar_t*,int,const wchar_t*,unsigned,bool){ExitProcess(3);}
namespace { namespace ssh_import {
extern "C" unsigned vp_ssh_import(const char*,size_t,const Saved*,size_t,void*,Emit){ExitProcess(4);}
}}
#define CHECK(x) do { if(!(x)){std::fprintf(stderr,"FAIL %d: %s\n",__LINE__,#x);return 1;} } while(false)
#ifdef VP_SETTINGS_WITH_STORE
// Optional second build: /DVP_SETTINGS_WITH_STORE portable_store.cpp
// and bcrypt.lib crypt32.lib. Never start the portable window.
int main(){
    namespace fs=std::filesystem;
    const auto root=fs::current_path()/L"linked-settings-disposable";
    CHECK(fs::create_directory(root));
    CHECK(SetEnvironmentVariableW(L"VULPORYN_TEST_DIR",root.c_str()));
    const auto dir=root/L"USB",file=dir/L"vulporyn.vp1";
    const std::string source="VPD1\t1\t1\t2\t2\nH\tDemo\ttest@host.invalid\tLab\t5\t1\t3\tWeb\nK\tnew\tF9\n";
    const Str fixture=L"synthetic-only 🌍";
    Str error;
    CHECK(portable::create(dir.native(),source,fixture,error));
    CHECK(portable::attach(dir.native(),fixture,error) && portable::payload()==source);
    Store db;db.readable=db.load();keys::load();
    CHECK(db.readable && db.items.size()==1 && keys::current[keys::Power]==VK_F9);
    CHECK(keys::store(keys::defaults()) && writeChoice(layoutFile,"inline\n") && portable::writeLog('A'));
    auto next=db.items;next[0].name=L"Updated";
    CHECK(db.commit(next,1));
    std::string wire;
    CHECK(portable_export(15,wire,error) && wire=="VPD1\t0\t1\t1\t1\nH\tUpdated\ttest@host.invalid\tLab\t5\t1\t3\tWeb\n");
    Store old; old.readable=old.load();CHECK(old.readable);
    ssh_import::Rows preview;
    CHECK(ssh_import::collect(&preview,L"Imported",L"demo@[::1]:2200",0,L"QA",ssh_import::Csv));
    CHECK(ssh_import::commit(db,preview,std::nullopt,error));
    CHECK(portable_export(15,wire,error) && wire.find("H\tImported\tdemo@[::1]:2200\tQA\t0\t0\t0\t\n")!=std::string::npos);
    CHECK(!ssh_import::commit(old,preview,L"Other",error) && portable::payload()==wire);
    puts("PASS portable import: source group, auto auth, stale preview refused");
    next=db.items;next[0].environment=1;next[0].guard=true;next[0].note=L"PRIVATE\n🌍";
    CHECK(db.commit(next,1));
    UI manager;manager.importing=true;manager.db=std::move(db);ui=&manager;
    ssh_catalog_seen(L"Updated",L"test@host.invalid",0,L"");
    CHECK(manager.db.items[0].recent>0 && manager.db.items[0].guard && manager.db.items[0].note==next[0].note);
    CHECK(manager.db.items[1].note.empty() && !manager.db.items[1].recent && !manager.db.items[1].guard);
    CHECK(portable_export(15,wire,error) && wire.find("\t1\tWeb\t\t1\t0\n")!=std::string::npos);
    CHECK(manager.db.commit(manager.db.items,1));
    ui=nullptr;db=std::move(manager.db);
    wire=portable::payload();
    CHECK(wire.find("\t505249564154450af09f8c8d\t1\t")!=std::string::npos);
    std::ifstream saved(file,std::ios::binary);
    std::string blob((std::istreambuf_iterator<char>(saved)),{});saved.close();
    CHECK(blob.size()==wire.size()+48 && blob.substr(0,4)=="VPE1" && blob.find("test@host.invalid")==std::string::npos);
    CHECK(blob.find("PRIVATE")==std::string::npos && blob.find("50524956415445")==std::string::npos);
    puts("PASS real portable: live recents during preview, guarded note retained, private copy redacted");
    CHECK(std::distance(fs::directory_iterator(dir),fs::directory_iterator{})==1);
    CHECK(fs::remove(file) && fs::remove(dir));
    CHECK(!db.commit({},0) && !portable::writeLog('0') && !keys::store(keys::defaults()));
    CHECK(portable::payload()==wire && fs::is_empty(root));
    puts("PASS real envelope: encrypted attach, merged commits, single file, unplug rollback without fallback");
}
#else
// Optional pipe-only handoff to vp_portable.decode/encode. No configuration
// reads: only the synthetic test endpoints accepted by ssh_valid above.
int interchange(std::string_view mode){
    std::string result;
    if(mode=="--defaults"){
        for(int i=0;i<keys::Count;++i){
            result+=portable_keys::names[i];result+='\t';
            result+=portable_keys::format(keys::items[i].key);result+='\n';
        }
    }else{
        if(mode=="--wire"){
            portable::bytes=u8"VPD1\t1\t1\t2\t2\nH\tТест 🌍\ttest@host.invalid\tLab\t5\t1\t3\tWeb Релиз\n"
                            "K\tsh\t\nK\tnew\tF9\nK\tssh\tCtrl+Alt+Z\nK\tcommands\tCtrl+PgUp\n";
        }else if(mode=="--roundtrip"){
            auto input=GetStdHandle(STD_INPUT_HANDLE);CHECK(GetFileType(input)==FILE_TYPE_PIPE);
            char chunk[8192];DWORD n;
            while(ReadFile(input,chunk,sizeof chunk,&n,nullptr)){
                CHECK(n && portable::bytes.size()+n<=settings::limit);
                portable::bytes.append(chunk,n);
            }
            CHECK(GetLastError()==ERROR_BROKEN_PIPE);
        }else return 5;
        // A codec round trip (not a user export) must preserve private metadata.
        settings::Data parsed;
        CHECK(settings::decode(portable::bytes,parsed) && settings::encode(parsed,result));
    }
    DWORD written=0;auto output=GetStdHandle(STD_OUTPUT_HANDLE);
    CHECK(GetFileType(output)==FILE_TYPE_PIPE && WriteFile(output,result.data(),DWORD(result.size()),&written,nullptr) && written==result.size());
    return 0;
}
int main(int argc,char** argv){
    if(argc==2) return interchange(argv[1]);
    const auto root=std::filesystem::current_path()/L"settings-disposable";
    CHECK(std::filesystem::create_directory(root));
    CHECK(SetEnvironmentVariableW(L"VULPORYN_TEST_DIR",root.c_str()));
    const std::string head="VPD1\t0\t0\t1\t0\n", host=u8"H\tТест 🌍\ttest@host.invalid\tLab\t5\t1\t3\tWeb Релиз\n";
    CHECK(portable_validate(head));
    const std::string prodRow="H\tDemo\ttest@host.invalid\tLab\t5\t1\t1\tweb";
    const auto rich=head+prodRow+"\t200af09f8c8d\t1\t9999999999\n";
    CHECK(portable_validate(head+"H\tHome\ttest@host.invalid\t\t0\t0\t4\t\n"));
    settings::Data parsed;std::string encoded;
    CHECK(settings::decode(rich,parsed) && parsed.hosts[0].note==L" \n🌍" && parsed.hosts[0].guard);
    CHECK(settings::encode(parsed,encoded) && encoded==rich);
    std::string limit;
    for(int i=0;i<256;++i) limit+="f09f8c8d";
    CHECK(portable_validate(head+prodRow+"\t"+limit+"\t0\t0\n"));
    CHECK(!portable_validate(head+prodRow+"\t"+limit+"20\t0\t0\n"));
    for(auto invalid:{"f","FF","0A","zz","ff","eda080","00","09","0d0a","1b","7f","c285","d89c","e2808e","e280a8","e280ad","e281a6"})
        CHECK(!portable_validate(head+prodRow+"\t"+invalid+"\t1\t0\n"));
    for(auto extra:{"\t","\t\t0","\t\t2\t0","\t\t0\t","\t\t0\t-1","\t\t0\t01","\t\t0\t1x","\t\t0\t10000000000","\t\t0\t1\t"})
        CHECK(!portable_validate(head+prodRow+extra+"\n"));
    CHECK(!portable_validate(head+"H\tHome\ttest@host.invalid\t\t0\t0\t4\t\t\t1\t1\n"));
    puts("PASS HOME, strict 11-column note/guard/recent, UTF-16 boundaries");
    CHECK(portable_validate(head+host+"H\t\tdemo@[::1]:2200\t\t0\t0\t0\t\n"));
    for(auto invalid:{"", "VPD1\t0\t0\t1\t0", "VPD1\t0\t0\t1\t0\r\n", "VPD1\t0\t0\t1\t0\t\n", "VPD1\t0\t0\t1\t3\n", "VPD1\t0\t1\t3\t1\n", "VPD1\t2\t0\t1\t0\n"}) CHECK(!portable_validate(invalid));
    for(auto invalid:{"\n","X\tunknown\n","H\t\ttest@host.invalid\t\t0\t0\t0\t\tkey\n","H\tname\tbad\t\t0\t0\t0\t\n",
                      "H\tx\ttest@host.invalid\t\t6\t0\t0\t\n","H\t\ttest@host.invalid\t\t0\t2\t0\t\n","H\t\ttest@host.invalid\t\t0\t0\t5\t\n"}) CHECK(!portable_validate(head+invalid));
    for(std::string bad:{"a\tB","a\rB","\xff","\xc0\x80","\xed\xa0\x80","\xef\xbb\xbf","\x1b","\xc2\x80",u8"\u0600",u8"\ue005",u8"\U000e0001"})
        CHECK(!portable_validate(head+"H\t"+bad+"\ttest@host.invalid\t\t0\t0\t0\t\n"));
    CHECK(!portable_validate(head+"H\t"+std::string(1,'\0')+"\ttest@host.invalid\t\t0\t0\t0\t\n"));
    for(auto bad:{"#tag"," a","a ","a  b","a,b","tag tAg","123456789012345678901234567890123","1 2 3 4 5 6 7 8 9 10 11 12 13"})
        CHECK(!portable_validate(head+"H\t\ttest@host.invalid\t\t0\t0\t0\t"+bad+"\n"));
    CHECK(!portable_validate(head+"H\t"+std::string(97,'x')+"\ttest@host.invalid\t\t0\t0\t0\t\n"));
    CHECK(!portable_validate(head+"H\t\ttest@host.invalid\t"+std::string(65,'x')+"\t0\t0\t0\t\n"));
    auto many=head;
    for(int i=0;i<4096;++i) many+="H\t\ttest@box"+std::to_string(i)+"\t\t0\t0\t0\t\n";
    CHECK(portable_validate(many) && !portable_validate(many+host));
    CHECK(!portable_validate(head+host+host));
    CHECK(!portable_validate(head+host+"H\tother\ttest@HOST.invalid:22\t\t0\t0\t0\t\n"));
    CHECK(!portable_validate(head+std::string(8388608,'x')+"\n"));
    puts("PASS VPD1 strict framing, UTF-8, addresses, metadata, bounds");
    const std::string changes="K\tsh\t\nK\tnew\tF9\nK\tssh\tCtrl+Alt+Z\nK\tcommands\tCtrl+PgUp\n";
    CHECK(portable_validate(head+host+changes));
    CHECK(portable_validate(head+"K\tnew\tCtrl+Shift+D\nK\tsh\tCtrl+Shift+T\n"));
    CHECK(!portable_validate(head+changes+host));
    for(auto invalid:{"K\tsh\n","K\tssh\tF1\t\n","K\tbad\tF1\n","K\tnew\tCtrl+Shift+T\n","K\tnew\tF1\nK\tnew\tF6\n",
                      "K\tsh\tF9\nK\tnew\tF9\n","K\tsh\tCtrl+K\n","K\tsh\tAlt+Ctrl+X\n","K\tsh\tCtrl+Alt+F1\n",
                      "K\tsh\tCtrl+F4\n","K\tssh\tAlt+Tab\n","K\tsh\tCtrl+C\nK\tselection\t\n","K\tsh\tA\n","K\tsh\tF01\n"})
        CHECK(!portable_validate(head+invalid));
    puts("PASS portable hotkey overrides, conflicts, disabled, Linux chords");
    std::string wire;Str error;
    CHECK(portable_export(15,wire,error) && error.empty() && wire==head);
    Store local;local.readable=local.load();
    Profile p{L"Тест 🌍",L"test@host.invalid",L"Lab",L"D:\\synthetic-key",2,5,true};
    p.tags=L"web релиз";p.environment=3;
    p.consent=Str(32,L'a')+spaces::identity(p.name,p.address,p.auth,p.key);
    CHECK(local.readable && local.commit({p},2));
    auto map=keys::defaults();map[keys::Power]=VK_F9;map[keys::Cmd]=0;
    map[keys::Commands]=keys::C+VK_PRIOR;
    CHECK(keys::store(map));
    CHECK(writeChoice(layoutFile,"wide\n") && writeChoice(catalogFile,"left\n") && writeChoice(L"log-highlight","B"));
    const std::string chosen="VPD1\t1\t1\t2\t2\n", plain=u8"H\tТест 🌍\ttest@host.invalid\t\t0\t0\t0\t\n";
    const std::string tagged=u8"H\tТест 🌍\ttest@host.invalid\tLab\t5\t1\t3\tweb релиз\n";
    const std::string bindings="K\tnew\tF9\nK\tsh\t\nK\tcommands\tCtrl+PgUp\n";
    for(unsigned mask=0;mask<16;++mask){
        if(!(mask&13)){CHECK(!portable_export(mask,wire,error) && wire.empty() && !error.empty());continue;}
        CHECK(portable_export(mask,wire,error) && error.empty() && portable_validate(wire));
        CHECK(wire==(mask&4?chosen:head)+(mask&1?(mask&2?tagged:plain):"")+(mask&8?bindings:""));
    }
    CHECK(!portable_export(17,wire,error));
    CHECK(local.commit(parsed.hosts,2));
    CHECK(portable_export(3,wire,error) && wire==head+prodRow+"\t\t1\t0\n");
    CHECK(portable_export(1,wire,error) && wire==head+"H\tDemo\ttest@host.invalid\t\t0\t0\t1\t\t\t1\t0\n");
    p.group.assign(65,L'X');
    CHECK(local.commit({p},2) && !portable_export(3,wire,error) && wire.empty() && !error.empty());
    CHECK(portable_export(1,wire,error) && wire==head+plain);
    CHECK(writeChoice(catalogFile,"oops") && !portable_export(4,wire,error) && wire.empty());
    CHECK(writeChoice(catalogFile,"left\n"));
    CHECK(std::ofstream(keys::path(),std::ios::binary).write("?",1));
    CHECK(!portable_export(8,wire,error) && wire.empty() && portable_export(4,wire,error) && wire==chosen);
    CHECK(keys::store(map));
    puts("PASS all 16 export masks, no identity/retry, strict selected local settings");
    portable::bytes=rich;portable::attached=true;
    Store live;
    CHECK((live.readable=live.load()) && live.items[0].recent==9999999999ULL);
    CHECK(portable_export(3,wire,error) && wire==head+prodRow+"\t\t1\t0\n");
    for(auto suffix:{"\t20\t1\t9999999999\n","\t200af09f8c8d\t0\t9999999999\n","\t200af09f8c8d\t1\t0\n"}){
        portable::bytes=head+prodRow+suffix;
        CHECK(!live.commit(live.items,1) && portable::bytes==head+prodRow+suffix);
    }
    portable::bytes=rich;
    CHECK(live.commit(live.items,0) && portable::bytes==rich);
    CHECK(ssh_catalog_flags(L"Demo",L"test@host.invalid",0,L"")==3);
    portable::writable=false;
    ssh_catalog_seen(L"Demo",L"test@host.invalid",0,L"");
    CHECK(portable::bytes==rich);
    portable::writable=true;
    portable::bytes=head+"H\t\ttest@host.invalid\t\t0\t0\t1\t\t20\t1\t0\n";
    CHECK(ssh_catalog_flags(L"test@host.invalid",L"test@host.invalid",0,L"")==3);
    ssh_catalog_seen(L"test@host.invalid",L"test@host.invalid",0,L"");
    Store anon;CHECK(anon.load(false) && anon.items[0].recent && anon.items[0].note==L" " && anon.items[0].guard);
    puts("PASS portable private metadata: stale writes rejected, export redacted, lock retained");
    portable::bytes=chosen+host+changes;
    portable::attached=true;
    CHECK(dataPath(L"sentinel").empty() && spaces::path(true).empty() && keys::path().empty());
    Store db,stale;
    db.readable=db.load();stale.readable=stale.load(false);
    CHECK(db.readable && stale.readable && db.items.size()==1 && db.preferred==2 && db.file.empty());
    CHECK(db.items[0].name==p.name && db.items[0].auth==0 && db.items[0].key.empty() && db.items[0].consent.empty());
    CHECK(db.items[0].tags==L"Web Релиз" && db.items[0].environment==3 && db.items[0].favorite);
    CHECK(spaces::retryToken(p.consent.substr(32)).empty());
    auto next=db.items;
    for(int auth:{1,2,3}){next[0].auth=auth;CHECK(!db.commit(next,1));}
    next=db.items;next[0].key=p.key;CHECK(!db.commit(next,1));
    next=db.items;next[0].consent=p.consent;CHECK(!db.commit(next,1));
    next=db.items;next[0].group=L"A\tB";CHECK(!db.commit(next,1));
    next=db.items;next[0].name=Str(1,0xd800);CHECK(!db.commit(next,1));
    CHECK(!db.commit({next[0],next[0]},1) && !db.commit(db.items,3));
    CHECK(portable::bytes==chosen+host+changes);
    next=db.items;next[0].favorite=false;
    portable::writable=false;
    CHECK(!db.commit(next,1) && db.items[0].favorite && db.preferred==2 && portable::bytes==chosen+host+changes);
    portable::writable=true;
    CHECK(db.commit(next,1) && !stale.commit({},0));
    CHECK(ssh_import::commit(db,{{L"Another",L"demo@[::1]:2200",{},true,true}},L"Tests",error));
    Store fresh;
    CHECK(fresh.load(false) && fresh.preferred==1 && fresh.items.size()==2 && !fresh.items[0].favorite);
    CHECK(fresh.items[0].tags==L"Web Релиз" && fresh.items[1].auth==0 && fresh.items[1].key.empty());
    CHECK(portable_validate(portable::bytes) && portable::bytes.find("K\tsh\t\n")!=std::string::npos);
    CHECK(db.commit({db.items[0]},1));
    puts("PASS portable Store, auto only, stale writes, failure rollback, import and isolation");
    keys::current=keys::defaults();keys::load();
    CHECK(keys::current[keys::Power]==VK_F9 && !keys::current[keys::Cmd]);
    CHECK(keys::current[keys::Palette]==(keys::C|keys::A|'Z'));
    auto old=keys::current;
    portable::bytes+="K\tclone\tF10\n";
    CHECK(!keys::store(keys::defaults()) && keys::current==old);
    keys::load();old=keys::current;
    auto bad=old;bad[keys::Power]=keys::C+'C';CHECK(!keys::store(bad));
    auto before=portable::bytes;
    portable::writable=false;
    CHECK(!keys::store(keys::defaults()) && keys::current==old && before==portable::bytes);
    portable::writable=true;
    keys::row=keys::Cmd;keys::change(keys::C|keys::A|'Q');
    keys::current={};keys::load();
    CHECK(keys::current[keys::Cmd]==(keys::C|keys::A|'Q'));
    CHECK(keys::store(keys::defaults()) && portable::bytes.find("\nK\t")==std::string::npos);
    CHECK(keys::store(map) && db.commit(db.items,2) && portable::bytes.find(bindings)!=std::string::npos);
    for(int id=0;id<keys::Count;++id){
        for(int vk=0;vk<2048;++vk) if(keys::valid(id,vk,true)) CHECK(portable_keys::parse(portable_keys::format(vk))==vk);
    }
    puts("PASS portable hotkey save/load/reset, rollback, manager merge and key round-trip");
    CHECK(ssh_wide_editor() && readChoice(catalogFile,"left\n") && portable::readLog()=='B');
    CHECK(writeChoice(layoutFile,"inline\n") && writeChoice(catalogFile,"top\n") && portable::writeLog('0'));
    CHECK(!ssh_wide_editor() && !readChoice(catalogFile,"left\n") && portable::readLog()=='0');
    CHECK(!portable::writeLog('Z') && !writeChoice(layoutFile,"left\n") && !writeChoice(L"unknown","wide\n"));
    CHECK(portable::writeLog('A') && portable::readLog()=='A');
    CHECK(db.commit(db.items,0) && portable::bytes.find(head)==0 && portable::bytes.find(bindings)!=std::string::npos);
    before=portable::bytes;
    CHECK(portable_export(15,wire,error) && wire==before);
    portable::writable=false;
    CHECK(!writeChoice(layoutFile,"wide\n") && !writeChoice(catalogFile,"left\n") && !portable::writeLog('B'));
    CHECK(portable::bytes==before && portable::readLog()=='A' && !ssh_wide_editor());
    portable::bytes="bad\n";portable::writable=true;
    CHECK(ssh_catalog_flags(L"Demo",L"test@host.invalid",0,L"")==-1);
    ssh_catalog_seen(L"Demo",L"test@host.invalid",0,L"");
    Store broken;CHECK(!broken.load() && !db.commit({},0) && !keys::store(map) && !portable::writeLog('B'));
    CHECK(!portable_export(15,wire,error) && wire.empty() && portable::bytes=="bad\n");
    portable::attached=false;
    Store verify;
    CHECK(verify.load(false) && verify.snapshot==local.snapshot);
    CHECK(ssh_wide_editor() && readChoice(catalogFile,"left\n") && portable::readLog()=='B');
    keys::current={};keys::load();CHECK(keys::current==map);
    CHECK(portable::writeLog('A') && readChoice(L"log-highlight","A"));
    puts("PASS editor/catalog/log/manager preferences, corrupt refusal and untouched local profile");
    portable::attached=true;
    portable::bytes=head+"H\t\thost.invalid\t\t0\t0\t0\t\n";
    Store anonymous;
    anonymous.readable=anonymous.load();
    CHECK(anonymous.readable && anonymous.items[0].address==L"host.invalid" && anonymous.items[0].name.empty());
    CHECK(anonymous.commit(anonymous.items,0) && portable::bytes==head+"H\t\thost.invalid\t\t0\t0\t0\t\n");
    auto metadataOnly=anonymous.items[0];metadataOnly.note=L"local";
    CHECK(editorRouteOK(metadataOnly,&anonymous.items[0]) && !editorRouteOK(metadataOnly,nullptr));
    CHECK(anonymous.commit({metadataOnly},0) && portable::bytes==head+"H\t\thost.invalid\t\t0\t0\t0\t\t6c6f63616c\t0\t0\n");
    CHECK(!portable_validate(head+"H\t\tdemo@[::1]:2200\t\t0\t0\t0\t\nH\t\tdemo@[0:0:0:0:0:0:0:1]:2200\t\t0\t0\t0\t\n"));
    Str normalized;
    CHECK(normalizeTags(L"#Web, web Релиз",normalized) && normalized==L"Web Релиз");
    CHECK(normalizeTags(L"Dev–Ops",normalized) && normalized==L"Dev–Ops");
    CHECK(!setRetry(p,true,nullptr) && p.consent.empty());
    puts("PASS portable edits keep tag spelling, never opt into retry or bind a missing login");
}
#endif
