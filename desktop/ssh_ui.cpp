#ifndef UNICODE
#define UNICODE
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <ws2tcpip.h>
#pragma comment(lib,"ws2_32.lib") // InetPtonW: numeric IPv6 only, no DNS
#include <windows.h>
#include <windowsx.h>
#include <commctrl.h>
#include <commdlg.h>
#include <dwmapi.h>
#include <uxtheme.h>
#include <algorithm>
#include <ctime>
#include <cwctype>
#include <functional>
#include <memory>
#include <optional>
#include <map>
#include <tuple>
#include <set>
#include <utility>
#include <string>
#include <string_view>
#include <vector>
#include "keys.h"
#include "workspaces.h"
#include <wincrypt.h>
#ifdef VP_PORTABLE
#include "portable_keys.h"
#include "portable.h"
#endif

extern "C" bool ssh_open(HWND,const wchar_t*,const wchar_t*,int,const wchar_t*,unsigned,bool saved);
extern "C" bool ssh_valid(const wchar_t*,int,const wchar_t*);
bool ssh_wide_editor();
std::vector<std::wstring> ssh_live_profiles();

namespace {
using Str = std::wstring;
using Profiles = std::vector<struct Profile>;
constexpr unsigned colors[]={0x5cdeb2,0x85bffa,0xc5a1ff,0xffbf69,0xff879c,0x76dce8};
constexpr auto panel=0x191f2e, field=0x101421, jade=0x5cdeb2, ink=0xe0e7f2,
               muted=0xa1b0c6, line=0x39455c, active=0x203b3d, red=0xff99a6;
constexpr const wchar_t* methods[]={L"Автоматически",L"Пароль",L"SSH-ключ",L"SSH-агент"};
constexpr const wchar_t* titles[]={L"Быстрое подключение",L"Серверы",L"SSH-подключения"};
enum Id { Search=101, Add, Close, List, Connect, Edit, All, Stars, Groups,
          Palette=110, Drawer, Catalog, Preferred, Import=115,
          Environment=116, Tag, OpenOnly, FilterLayout, EnvFirst=120, EnvLast=125,
          Recent=130, ClearRecent, Details, NoteView,
          Name=201, Address, Group, Auth, Key, Browse, Favorite, Save, Cancel, Remove, Retry=211,
          Tags=212, ProfileEnv, Note, Guard, Swatch=220 };
constexpr int prod=1, homeEnv=4;
constexpr LPCWSTR envNames[]={L"Не задано",L"PROD · Рабочее",L"Тестовое",L"Разработка",L"HOME"};
constexpr unsigned envColors[]={muted,0xffca81,0x9bcaff,0xc0aff8,jade};
// Keep the old 'unset' filter at 124. HOME is appended, never a modulo alias.
constexpr int envValues[]={0,prod,2,3,0,homeEnv};
constexpr LPCWSTR envFilters[]={L"Все среды",envNames[prod],envNames[2],envNames[3],envNames[0],envNames[homeEnv]};
static_assert(std::size(envFilters)==EnvLast-EnvFirst+1 && std::size(envFilters)==std::size(envValues));
#ifdef VP_PORTABLE
namespace settings {bool fieldOK(const Str&,size_t);}
bool portableMode(){return portable::active();}
#else
constexpr bool portableMode(){return false;}
#endif
// Metadata is never part of a login address, key path or retry generation.
Str folded(const Str& s){
    if(s.empty()) return {};
    int n=LCMapStringEx(LOCALE_NAME_INVARIANT,LCMAP_LOWERCASE,s.data(),int(s.size()),nullptr,0,nullptr,nullptr,0);
    Str out(n,0);
    if(!n || !LCMapStringEx(LOCALE_NAME_INVARIANT,LCMAP_LOWERCASE,s.data(),int(s.size()),out.data(),n,nullptr,nullptr,0)) return {};
    return out;
}
std::vector<Str> tokens(const Str& s,LPCWSTR separators){
    std::vector<Str> out;
    for(auto at=s.find_first_not_of(separators);at!=Str::npos;){
        auto end=s.find_first_of(separators,at);
        out.push_back(s.substr(at,end-at));
        at=s.find_first_not_of(separators,end);
    }
    return out;
}
bool normalizeTags(const Str& raw,Str& out){
    if(raw.size()>1024) return false;
    std::set<Str> seen;
    out.clear();
    for(auto word:tokens(raw,L" ,\t")){
        if(word[0]==L'#') word.erase(0,1);
        auto tag=folded(word);
        if(tag.empty() || !WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,tag.data(),int(tag.size()),nullptr,0,nullptr,nullptr)) return false;
#ifdef VP_PORTABLE
        if(portableMode()){
            if(!settings::fieldOK(word,32) || word.find(L'#')!=Str::npos) return false;
        }else
#endif
        {
            if(tag.size()>32) return false;
            for(auto c:tag) if(c==L'#' || c<33 || (c>=127 && c<=160) || (c>=0x2000 && c<=0x206f) || c==0xfeff) return false;
        }
        if(!seen.insert(tag).second) continue;
        if(seen.size()>12) return false;
        if(!out.empty()) out+=L' ';
        out+=portableMode()?word:tag;
    }
    return true;
}
Str displayTags(const Str& tags){
    Str out;
    for(auto& tag:tokens(tags,L" ")) out+=(out.empty()?L"#":L"  #")+tag;
    return out;
}
struct Profile {
    Str name,address,group,key;
    int auth=0, color=0;
    bool favorite=false;
    Str consent; // VSH2+: random opt-in generation followed by spaces::identity.
    Str tags;
    int environment=0;
    Str note;
    bool guard=false;
    unsigned long long recent=0;
    bool extended() const {return !note.empty() || guard || recent;}
};
constexpr size_t noteLimit=512;
bool catalogOK(const Profile& p){
    if((p.guard && p.environment!=prod) || p.recent>9999999999ULL || p.note.size()>noteLimit) return false;
    for(auto c:p.note) if((c<32 && c!=L'\n') || (c>=127 && c<=159) || c==0x061c || c==0x200e || c==0x200f ||
                          (c>=0x2028 && c<=0x202e) || (c>=0x2066 && c<=0x2069)) return false;
    return p.note.empty() || WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,p.note.data(),int(p.note.size()),nullptr,0,nullptr,nullptr)>0;
}
template<class Part> bool parseRecent(Part s,Profile& p){
    if(s.empty() || s.size()>10 || (s.size()>1 && s.front()=='0')) return false;
    p.recent=0;
    for(auto c:s){
        if(c<'0' || c>'9') return false;
        p.recent=p.recent*10+(c-'0');
    }
    return true;
}
Str editorNote(const Str& s){
    Str out;
    for(auto c:s){if(c==L'\n') out+=L'\r';out+=c;}
    return out;
}
Str storedNote(const Str& s){
    Str out;
    for(size_t i=0;i<s.size();++i){
        if(s[i]==L'\r' && i+1<s.size() && s[i+1]==L'\n') ++i;
        out+=s[i];
    }
    return out;
}
auto editedRecent(const Profile& draft,const Profile& previous){
    return draft.address==previous.address && draft.auth==previous.auth && draft.key==previous.key?previous.recent:0;
}
bool editorRouteOK(const Profile& p,const Profile* previous){
    // A validated portable Linux profile can lack a login. Allow edits without
    // inventing one; connect() still requires an explicit user on Windows.
    if(portableMode() && previous && p.address==previous->address && p.address.find(L'@')==Str::npos &&
       !p.auth && p.key.empty()) return true;
    return ssh_valid(p.address.c_str(),p.auth,p.key.c_str());
}
Profiles withoutRecent(Profiles items){
    for(auto& p:items) p.recent=0;
    return items;
}
int filterPosition(const std::vector<Str>& choices,const Str& value){
    auto it=std::find(choices.begin(),choices.end(),value);
    return it==choices.end()?0:1+int(it-choices.begin());
}
Str lastLogin(const Profile& p){
    std::tm local{};wchar_t time[32]{};
    auto epoch=std::time_t(p.recent);
    if(!epoch || localtime_s(&local,&epoch) || !std::wcsftime(time,std::size(time),L"%d.%m.%y %H:%M",&local)) return L"—";
    return time;
}
Str rawText(HWND w){
    Str s(GetWindowTextLength(w)+1,L'\0');
    s.resize(GetWindowText(w,s.data(),int(s.size())));
    return s;
}
Str text(HWND w){
    auto s=rawText(w);
    auto i=s.find_first_not_of(L" \t\r\n");
    return i==Str::npos ? Str{} : s.substr(i,s.find_last_not_of(L" \t\r\n")-i+1);
}
Str dataPath(LPCWSTR name,bool create=true){
#ifdef VP_PORTABLE
    if(portable::active()) return {};
#endif
    Str path(32768,0);
    SetLastError(ERROR_SUCCESS);
    DWORD n=GetEnvironmentVariable(L"VULPORYN_TEST_DIR",path.data(),DWORD(path.size()));
    bool test=n || GetLastError()!=ERROR_ENVVAR_NOT_FOUND;
    if(!test) n=GetEnvironmentVariable(L"LOCALAPPDATA",path.data(),DWORD(path.size()));
    if(!n || n>=path.size()) return {};
    path.resize(n);
    if(!test) path+=L"\\Vulporyn";
    if(create && !CreateDirectory(path.c_str(),nullptr) && GetLastError()!=ERROR_ALREADY_EXISTS) return {};
    return path+L"\\"+name;
}
constexpr auto layoutFile=L"ssh-editor-layout";
constexpr auto catalogFile=L"ssh-catalog-layout";
bool localChoice(LPCWSTR name,std::string& value){
    Str file=dataPath(name,false);
    if(file.empty()) return false;
    HANDLE f=CreateFile(file.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
    if(f==INVALID_HANDLE_VALUE) return GetLastError()==ERROR_FILE_NOT_FOUND || GetLastError()==ERROR_PATH_NOT_FOUND;
    char bytes[16]; DWORD n=0;
    bool ok=ReadFile(f,bytes,sizeof(bytes),&n,nullptr) && n && n<sizeof(bytes);
    CloseHandle(f);
    if(ok) value.assign(bytes,n);
    return ok;
}
#ifdef VP_PORTABLE
namespace settings {bool choice(std::wstring_view name,std::string& value,bool write);}
#endif
bool getChoice(LPCWSTR name,std::string& value){
#ifdef VP_PORTABLE
    if(portable::active()) return settings::choice(name,value,false);
#endif
    return localChoice(name,value);
}
bool readChoice(LPCWSTR name,std::string_view expected){
    std::string value;
    return getChoice(name,value) && value==expected;
}
bool writeChoice(LPCWSTR name,std::string_view value){
#ifdef VP_PORTABLE
    if(portable::active()){
        std::string selected(value);
        return settings::choice(name,selected,true);
    }
#endif
    Str file=dataPath(name);
    if(file.empty()) return false;
    Str tmp=file+L"."+std::to_wstring(GetCurrentProcessId())+L"."+std::to_wstring(GetTickCount64())+L".tmp";
    HANDLE f=CreateFile(tmp.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
    if(f==INVALID_HANDLE_VALUE) return false;
    DWORD n=0;
    bool ok=WriteFile(f,value.data(),DWORD(value.size()),&n,nullptr) && n==value.size() && FlushFileBuffers(f);
    CloseHandle(f);
    if(ok && MoveFileEx(tmp.c_str(),file.c_str(),MOVEFILE_REPLACE_EXISTING|MOVEFILE_WRITE_THROUGH)) return true;
    DeleteFile(tmp.c_str());
    return false;
}
// Bind each generation to the name + route, not to the row number or address alone.
// A duplicate (even one with retry off) must not revive consent when later deleted.
using Route=std::tuple<std::wstring_view,std::wstring_view,int,std::wstring_view>;
Route route(const Profile& p){return {p.name,p.address,p.auth,p.key};}
bool matches(const Profile& p,LPCWSTR name,LPCWSTR address,int auth,LPCWSTR key){
    return address && *address && name && key && p.address==address && p.auth==auth && p.key==key &&
           (p.name==name || (p.name.empty() && p.address==name));
}
// Pass the original only for an untouched checkbox. A fresh opt-in always gets
// a new generation, including off/on within the same unsaved draft.
bool setRetry(Profile& p,bool checked,const Profile* original){
    p.consent.clear();
    if(portableMode()) return !checked;
    if(!checked || p.auth!=2 || p.key.empty()) return true;
    if(original && !original->consent.empty()){
        if(route(*original)==route(p)) p.consent=original->consent;
        return true;
    }
    auto id=spaces::identity(p.name,p.address,p.auth,p.key);
    HCRYPTPROV provider{};
    BYTE random[16]{};
    if(id.empty() || !CryptAcquireContextW(&provider,nullptr,nullptr,PROV_RSA_AES,CRYPT_VERIFYCONTEXT)) return false;
    bool ok=CryptGenRandom(provider,sizeof(random),random)!=FALSE;
    CryptReleaseContext(provider,0);
    if(!ok) return false;
    constexpr auto hex=L"0123456789abcdef";
    for(auto b:random){p.consent+=hex[b>>4];p.consent+=hex[b&15];}
    p.consent+=id;
    return true;
}
bool checkConsents(Profiles& items,bool loading){
    std::map<Route,int> counts;
    std::set<Str> generations;
    for(const auto& p:items){
        for(const auto* s:{&p.name,&p.address,&p.group,&p.key}){
            if(!s->empty() && !WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,s->data(),int(s->size()),
                                                   nullptr,0,nullptr,nullptr)) return false;
        }
        ++counts[route(p)];
    }
    for(auto& p:items){
        if(p.consent.empty()) continue;
        if(p.consent.size()!=96 || p.consent.find_first_not_of(L"0123456789abcdef")!=Str::npos ||
           p.consent.find_first_not_of(L'0')>=32 || !generations.insert(p.consent.substr(0,32)).second) return false;
        const auto& k=p.key;
        if(p.auth!=2 || p.name.empty() || k.size()<4 || k.size()>4096 ||
           !((k[0]>=L'a' && k[0]<=L'z') || (k[0]>=L'A' && k[0]<=L'Z')) || k[1]!=L':' ||
           (k[2]!=L'\\' && k[2]!=L'/') || k.find_first_of(L"\"%$")!=Str::npos ||
           counts[route(p)]!=1 || p.consent.compare(32,64,spaces::identity(p.name,p.address,p.auth,p.key))){
            if(!loading) return false;
            p.consent.clear();
        }
    }
    return true;
}
// Only for validated addresses. Match the login literally, fold the host and
// compare numeric ports. Never replace the saved route, key or retry identity.
Str addressKey(const Str& address){
    auto at=address.find(L'@');
    auto start=at==Str::npos?0:at+1;
    auto colon=address.find(L':',address[start]==L'['?address.find(L']',start):start);
    auto host=folded(address.substr(start,colon-start));
    if(host.empty()) return {};
    if(host.front()==L'['){
        IN6_ADDR ipv6{};
        if(InetPtonW(AF_INET6,host.substr(1,host.size()-2).c_str(),&ipv6)!=1) return {};
        host=L"[";
        for(auto byte:ipv6.u.Byte) host+=wchar_t(byte);
    }
    auto port=colon==Str::npos?22ul:wcstoul(address.c_str()+colon+1,nullptr,10);
    return address.substr(0,start)+host+L":"+std::to_wstring(port);
}
#ifdef VP_PORTABLE
#include "portable_settings.inl"
#endif
// UTF-16, version + view, then length-delimited metadata. Never read a key file.
struct Store {
    Str file,snapshot;
    Profiles items;
    int preferred=0;
    bool readable=false;
    bool read(Str& bytes,bool missingDirectory=false){
        if(file.empty()) return false;
        HANDLE f=CreateFile(file.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_DELETE,nullptr,OPEN_EXISTING,0,nullptr);
        if(f==INVALID_HANDLE_VALUE) return GetLastError()==ERROR_FILE_NOT_FOUND || (missingDirectory && GetLastError()==ERROR_PATH_NOT_FOUND);
        LARGE_INTEGER size{};
        bool ok=GetFileSizeEx(f,&size) && size.QuadPart>=10 && size.QuadPart<=8388608 && !(size.LowPart%2);
        if(ok){
            bytes.resize(size.LowPart/2);
            DWORD n=0;
            ok=ReadFile(f,bytes.data(),size.LowPart,&n,nullptr) && n==size.LowPart;
        }
        CloseHandle(f);
        return ok;
    }
    bool load(bool create=true){
#ifdef VP_PORTABLE
        if(portable::active()){
            settings::Data current;
            if(!settings::decode(portable::payload(),current)) return false;
            file.clear();snapshot.clear();items=std::move(current.hosts);preferred=current.view;
            return true;
        }
#endif
        file=dataPath(L"ssh-profiles.v1",create);
        if(!read(snapshot,!create)) return false;
        if(snapshot.empty()) return true;
        bool v4=snapshot.compare(0,4,L"VSH4")==0;
        bool v3=v4 || snapshot.compare(0,4,L"VSH3")==0;
        bool v2=v3 || snapshot.compare(0,4,L"VSH2")==0;
        if((!v2 && snapshot.compare(0,4,L"VSH1")) || snapshot[4]>2) return false;
        Profiles result;
        for(size_t i=5;i<snapshot.size();){
            if(snapshot.size()-i<7 || result.size()>=4096) return false;
            Profile p;
            p.auth=snapshot[i++]; p.color=snapshot[i++];
            if(p.auth>3 || p.color>=int(std::size(colors)) || snapshot[i]>1) return false;
            p.favorite=snapshot[i++]!=0;
            for(auto s:{&p.name,&p.address,&p.group,&p.key,&p.consent}){
                if(!v2 && s==&p.consent) break;
                if(i==snapshot.size()) return false;
                size_t len=snapshot[i++];
                if(len>snapshot.size()-i || len>32767) return false;
                s->assign(snapshot,i,len); i+=len;
                if(s->find_first_of(L"\r\n\0",0,3)!=Str::npos) return false;
            }
            if(v3){
                if(snapshot.size()-i<2 || snapshot[i]>(v4?homeEnv:3)) return false;
                p.environment=snapshot[i++];
                size_t len=snapshot[i++];
                if(len>snapshot.size()-i || len>1024) return false;
                Str raw=snapshot.substr(i,len); i+=len;
                if(!normalizeTags(raw,p.tags) || p.tags!=raw) return false;
            }
            if(v4){
                if(snapshot.size()-i<3) return false;
                size_t len=snapshot[i++];
                if(len>noteLimit || len>snapshot.size()-i-2) return false;
                p.note.assign(snapshot,i,len);i+=len;
                if(snapshot[i]>1) return false;
                p.guard=snapshot[i++]!=0;
                len=snapshot[i++];
                if(len>snapshot.size()-i || !parseRecent(std::wstring_view(snapshot).substr(i,len),p) || !catalogOK(p)) return false;
                i+=len;
            }
            result.push_back(std::move(p));
        }
        if(v2 && !checkConsents(result,true)) return false;
        preferred=snapshot[4]; items=std::move(result);
        return true;
    }
    bool sameSnapshot(const Store& other) const {
        if(!readable || file!=other.file || preferred!=other.preferred) return false;
#ifdef VP_PORTABLE
        if(portable::active()) return std::equal(items.begin(),items.end(),other.items.begin(),other.items.end(),settings::sameHost);
#endif
        return snapshot==other.snapshot;
    }
    bool commit(Profiles next,int view){
        if(!readable || next.size()>4096 || unsigned(view)>2) return false;
#ifdef VP_PORTABLE
        if(portable::active()){
            // Merge just the manager fields into the latest document: hotkey and
            // layout edits must survive while the manager stays open.
            settings::Data current;
            if(!file.empty() || !settings::decode(portable::payload(),current) || current.view!=preferred ||
               !std::equal(items.begin(),items.end(),current.hosts.begin(),current.hosts.end(),settings::sameHost)) return false;
            current.hosts=std::move(next);current.view=view;
            if(!settings::save(current)) return false;
            items=std::move(current.hosts);preferred=view;return true;
        }
#endif
        bool v4=std::any_of(next.begin(),next.end(),[](const auto& p){return p.extended() || p.environment==homeEnv;});
        bool v3=v4 || std::any_of(next.begin(),next.end(),[](const auto& p){return !p.tags.empty() || p.environment;});
        bool v2=v3 || std::any_of(next.begin(),next.end(),[](const auto& p){return !p.consent.empty();});
        if(v2 && !checkConsents(next,false)) return false;
        Str bytes=v4?L"VSH4":v3?L"VSH3":v2?L"VSH2":L"VSH1";
        bytes+=wchar_t(view);
        for(auto& p:next){
            bytes+=wchar_t(p.auth); bytes+=wchar_t(p.color); bytes+=wchar_t(p.favorite);
            for(auto s:{&p.name,&p.address,&p.group,&p.key,&p.consent}){
                if(!v2 && s==&p.consent) break;
                if(s->size()>32767 || s->find_first_of(L"\r\n\0",0,3)!=Str::npos) return false;
                bytes+=wchar_t(s->size()); bytes+=*s;
            }
            if(v3){
                Str canonical;
                if(unsigned(p.environment)>=std::size(envNames) || !normalizeTags(p.tags,canonical) || canonical!=p.tags) return false;
                bytes+=wchar_t(p.environment); bytes+=wchar_t(p.tags.size()); bytes+=p.tags;
            }
            if(v4){
                if(!catalogOK(p)) return false;
                bytes+=wchar_t(p.note.size());bytes+=p.note;bytes+=wchar_t(p.guard);
                auto epoch=std::to_wstring(p.recent);
                bytes+=wchar_t(epoch.size());bytes+=epoch;
            }
        }
        if(bytes.size()>4194304) return false;
        // Serialize writers and reject stale windows instead of losing another instance's changes.
        Str lock=file+L".lock",temp=file+L".tmp";
        HANDLE guard=CreateFile(lock.c_str(),GENERIC_WRITE,0,nullptr,OPEN_ALWAYS,FILE_FLAG_DELETE_ON_CLOSE,nullptr);
        if(guard==INVALID_HANDLE_VALUE) return false;
        Str current;
        bool ok=read(current) && current==snapshot;
        if(ok){
            DeleteFile(temp.c_str());
            HANDLE f=CreateFile(temp.c_str(),GENERIC_WRITE,0,nullptr,CREATE_NEW,FILE_ATTRIBUTE_NORMAL,nullptr);
            ok=f!=INVALID_HANDLE_VALUE;
            if(ok){
                DWORD n=0,length=DWORD(bytes.size()*2);
                ok=WriteFile(f,bytes.data(),length,&n,nullptr) && n==length && FlushFileBuffers(f);
                CloseHandle(f);
                ok=ok && MoveFileEx(temp.c_str(),file.c_str(),MOVEFILE_REPLACE_EXISTING|MOVEFILE_WRITE_THROUGH);
                if(!ok) DeleteFile(temp.c_str());
            }
        }
        CloseHandle(guard);
        if(ok){items=std::move(next); snapshot=std::move(bytes); preferred=view;}
        return ok;
    }
};
#include "ssh_import.h"

COLORREF rgb(unsigned c){return RGB(c>>16,c>>8,c);}
void box(HDC dc,RECT r,unsigned bg,unsigned edge,int radius=0){
    auto b=SelectObject(dc,GetStockObject(DC_BRUSH)),p=SelectObject(dc,GetStockObject(DC_PEN));
    SetDCBrushColor(dc,rgb(bg)); SetDCPenColor(dc,rgb(edge));
    RoundRect(dc,r.left,r.top,r.right,r.bottom,radius,radius);
    SelectObject(dc,b); SelectObject(dc,p);
}
void label(HDC dc,RECT r,const Str& s,HFONT font,unsigned color=ink,UINT align=DT_LEFT){
    auto prev=SelectObject(dc,font);
    SetBkMode(dc,TRANSPARENT); SetTextColor(dc,rgb(color));
    DrawText(dc,s.c_str(),-1,&r,DT_SINGLELINE|DT_VCENTER|DT_NOPREFIX|DT_END_ELLIPSIS|align);
    SelectObject(dc,prev);
}
// Draw the hint even with classic common controls (no v6 manifest).
LRESULT CALLBACK controlProc(HWND c,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR kind,DWORD_PTR font){
    if(msg==WM_MOUSEMOVE && kind==2){
        TRACKMOUSEEVENT track{sizeof(track),TME_LEAVE,c,0};
        if(!GetProp(c,L"JadeHover")){
            TrackMouseEvent(&track);SetProp(c,L"JadeHover",HANDLE(INT_PTR(1)));InvalidateRect(c,nullptr,FALSE);
        }
    }
    if(msg==WM_MOUSELEAVE && kind==2){RemoveProp(c,L"JadeHover");InvalidateRect(c,nullptr,FALSE);}
    if(kind==2 || (msg!=WM_PAINT && msg!=WM_PRINTCLIENT)) return DefSubclassProc(c,msg,wp,lp);
    if(kind==1){
        PAINTSTRUCT ps{};HDC dc=msg==WM_PAINT?BeginPaint(c,&ps):HDC(wp);
        RECT r;GetClientRect(c,&r);int unit=(r.bottom-r.top)/3;
        box(dc,r,field,GetFocus()==c?jade:line,unit);
        RECT arrow=r;arrow.left=r.right-unit*3;
        label(dc,arrow,L"⌄",HFONT(font),muted,DT_CENTER);
        r.left+=unit;r.right=arrow.left;label(dc,r,text(c),HFONT(font));
        if(msg==WM_PAINT) EndPaint(c,&ps);
        return 0;
    }
    LRESULT result=DefSubclassProc(c,msg,wp,lp);
    if(!GetWindowTextLength(c)){
        HDC dc=msg==WM_PAINT?GetDC(c):HDC(wp);
        RECT r;GetClientRect(c,&r);r.left+=3;
        int id=GetDlgCtrlID(c);
        LPCWSTR hint=id==Search?L"Имя, адрес или #тег":id==Name?L"Домашний сервер":
                     id==Address?L"user@host:22":id==Group?L"Без группы":id==Tags?L"nginx, docker":L"Путь к файлу";
        label(dc,r,hint,HFONT(font),muted);
        if(msg==WM_PAINT) ReleaseDC(c,dc);
    }
    return result;
}
LRESULT CALLBACK listProc(HWND,UINT,WPARAM,LPARAM,UINT_PTR,DWORD_PTR);
struct UI {
    HWND h{},owner{};
    HFONT normal{},captionFont{},heading{},symbol{};
    HBRUSH dark{};
    Store db;
    Profile quick;
    std::vector<int> rows;
    std::vector<Str> groups;
    Str error,filter,tag;
    Str catalogQuery;
    int catalogTop=0,catalogRow=-1;
    std::vector<Str> tagOptions,live;
    std::vector<bool> opened;
    int env=0;
    bool onlyOpen=false,left=false,recentsDirty=false,recentOnly=false,detailed=false,production=false;
    SIZE ownerSize{};
    static constexpr int editorWidth=624;
    bool rail() const {return mode==2 && left && width>=770;}
    int listX() const {return rail()?188:8;}
    int listY() const {return mode==0?91:rail()?94:129;}
    bool noteSide() const {return detailed && width-listX()>=715;}
    int noteSpace() const {return detailed?116:72;}
    int listHeight() const {return height-listY()-102-(noteSide()?0:noteSpace());}
    int listWidth() const {return width-listX()-8-(noteSide()?252:0);}
    int previewX() const {return listX()+(noteSide()?listWidth()+8:0);}
    int previewY() const {return listY()+(noteSide()?0:listHeight()+4);}
    bool filtered() const {return onlyStars || !filter.empty() || env || !tag.empty() || onlyOpen || recentOnly;}
    int mode=0,dpi=96,width=0,height=0,split=0,editing=-2,color=0;
    bool favorite=false,building=false,onlyStars=false,withKey=false,wide=false;
    bool importing=false,retryTouched=false;
    void openImport();
    // Logical coordinates shared by field frames, child controls and popup sizing.
    static constexpr int margin=13, column=95, rowHeight=30, pitch=36, firstRow=47;
    static constexpr int retryHeight=23, noteHeight=62;
    int retryY() const {return firstRow+5*pitch+rowHeight+19;}
    int keyOptionsY() const {return retryY()+retryHeight+3;}
    int noteY() const {return withKey?keyOptionsY():firstRow+5*pitch+21;}
    int guardY() const {return noteY()+noteHeight+5;}
    int optionsY() const {return guardY()+(production?retryHeight+4:3);}
    int footerY() const {return optionsY()+(wide?38:49);}
    int px(int v) const {return MulDiv(v,dpi,96);}
    RECT rect(int x,int y,int w,int ht) const {return {px(x),px(y),px(x+w),px(y+ht)};}
    HWND ctl(int id) const {return GetDlgItem(h,id);}
    LRESULT send(int id,UINT msg,WPARAM a=0,LPARAM b=0) const {return SendMessage(ctl(id),msg,a,b);}
    int selection() const {return int(send(List,LB_GETCURSEL));}
    int index() const {int n=selection();return n>=0 && n<int(rows.size())?rows[n]:-2;}
    Profile& row(int i){return rows[i]<0?quick:db.items[rows[i]];}
    void fonts(){
        for(auto f:{normal,captionFont,heading,symbol}) if(f) DeleteObject(f);
        auto make=[&](int size,int weight,LPCWSTR face=L"Segoe UI"){
            return CreateFont(-px(size),0,0,0,weight,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,face);
        };
        normal=make(14,400); captionFont=make(12,400); heading=make(16,600); symbol=make(17,400,L"Segoe MDL2 Assets");
    }
    HWND child(int id,LPCWSTR cls,LPCWSTR title,DWORD style,int x,int y,int w,int ht){
        HWND c=CreateWindowEx(0,cls,title,WS_CHILD|WS_VISIBLE|WS_TABSTOP|style,px(x),px(y),px(w),px(ht),h,HMENU(INT_PTR(id)),GetModuleHandle(nullptr),nullptr);
        SendMessage(c,WM_SETFONT,WPARAM(normal),0);
        if(id!=List && id!=Note && id!=NoteView) SetWindowSubclass(c,controlProc,!lstrcmp(cls,L"EDIT")?0:!lstrcmp(cls,L"COMBOBOX")?1:2,DWORD_PTR(normal));
        return c;
    }
    void button(int id,LPCWSTR title,int x,int y,int w,int ht=30){
        child(id,L"BUTTON",title,BS_OWNERDRAW|BS_NOTIFY,x,y,w,ht);
    }
    void input(int id,const Str& value,int x,int y,int w,int limit){
        child(id,L"EDIT",value.c_str(),ES_AUTOHSCROLL,x,y,w,20);
        send(id,EM_SETLIMITTEXT,limit);
    }
    void combo(int id,int x,int y,int w){
        HWND c=child(id,L"COMBOBOX",L"",CBS_DROPDOWNLIST|CBS_HASSTRINGS|CBS_OWNERDRAWFIXED|WS_VSCROLL,x,y,w,230);
        SetWindowTheme(c,L"DarkMode_CFD",nullptr);
        send(id,CB_SETITEMHEIGHT,WPARAM(-1),px(24)); send(id,CB_SETITEMHEIGHT,0,px(27));
    }
    void place(){
        RECT r{}; GetClientRect(owner,&r); MapWindowPoints(owner,nullptr,(POINT*)&r,2);
        MONITORINFO mi{sizeof(mi)}; GetMonitorInfo(MonitorFromWindow(owner,MONITOR_DEFAULTTONEAREST),&mi);
        RECT a=mi.rcWork;
        dpi=GetDpiForWindow(owner); if(!dpi) dpi=96;
        bool side=editing==-2 && mode==1;
        ownerSize={r.right-r.left,r.bottom-r.top};
        int w=editing!=-2?editorWidth:side?335:mode==0?540:std::clamp(MulDiv(r.right-r.left,96,dpi)-48,650,940);
        int ht=editing!=-2?footerY()+32+margin:mode==0?354:std::clamp(MulDiv(r.bottom-r.top,96,dpi)-(side?30:54),450,side?1400:740);
        // Reserve the key and retry rows in the DPI calculation, not in the compact form.
        int fullHeight=ht+(editing!=-2?keyOptionsY()-noteY()+(production?0:retryHeight+1):0);
        dpi=std::min({dpi,MulDiv(a.right-a.left,96,w),MulDiv(a.bottom-a.top,96,fullHeight)});
        width=w;height=ht;split=w;
        int x=side?r.left:(r.left+r.right-px(w))/2;
        int y=side?r.top+px(30):mode==0 && editing==-2?r.top+px(95):(r.top+r.bottom-px(ht)+px(30))/2;
        x=std::max<int>(a.left,std::min<int>(x,a.right-px(w)));
        y=std::max<int>(a.top,std::min<int>(y,a.bottom-px(ht)));
        SetWindowPos(h,nullptr,x,y,px(w),px(ht),SWP_NOZORDER|SWP_NOACTIVATE);
        int corner=side?1:2; DwmSetWindowAttribute(h,33,&corner,sizeof(corner));
    }
    void refreshDetails(){
        if(mode==2){
            ShowWindow(ctl(Connect),index()!=-2?SW_SHOWNA:SW_HIDE);
            ShowWindow(ctl(Edit),index()>=0?SW_SHOWNA:SW_HIDE);
            bool saved=index()>=0;
            auto note=saved?editorNote(row(selection()).note):Str{};
            SetWindowText(ctl(NoteView),saved && note.empty()?L"Без заметки":note.c_str());
            ShowWindow(ctl(NoteView),saved?SW_SHOWNA:SW_HIDE);
            ShowWindow(ctl(ClearRecent),recentOnly && saved?SW_SHOWNA:SW_HIDE);
        }
        InvalidateRect(h,nullptr,FALSE);
    }
    bool section(int i){return mode==1 && !onlyStars && filter.empty() && (i==0 || row(i-1).group!=row(i).group);}
    void collectRows(const Str& q){
        rows.clear();
        auto words=tokens(folded(q),L" \t");
        auto explicitLogin=q.find(L'@')!=Str::npos && q.find_first_of(L"# \t")==Str::npos;
        Str wanted=explicitLogin && ssh_valid(q.c_str(),0,L"")?addressKey(q):Str{};
        std::vector<int> priority(db.items.size());
        bool exact=false;
        for(int i=0;i<int(db.items.size());++i){
            auto& p=db.items[i];
            if((onlyStars && !p.favorite) || (!filter.empty() && p.group!=filter) ||
               (onlyOpen && !opened[i]) || (recentOnly && !p.recent) || (env && p.environment!=envValues[env])) continue;
            auto has=[&](const Str& t){
                if(t.empty()) return false;
                return (L" "+folded(p.tags)+L" ").find(L" "+folded(t)+L" ")!=Str::npos;
            };
            if(!tag.empty() && !has(tag)) continue;
            // Validate as auto, without opening identity files. A protected
            // equivalent outranks even a literal, favorite writable duplicate.
            if(!wanted.empty() && ssh_valid(p.address.c_str(),0,L"") && addressKey(p.address)==wanted){
                exact=true;
                priority[i]=p.guard?2:1;
            }else if(explicitLogin && filtered()){
                continue; // Never fall through to a prefix or a quick row under filters.
            }else if(!words.empty()){
                auto haystack=folded(p.name+L"\n"+p.address+L"\n"+p.group+L"\n"+p.tags);
                if(!std::all_of(words.begin(),words.end(),[&](const Str& word){
                    return word.front()==L'#'?has(word.substr(1)):haystack.find(word)!=Str::npos;
                })) continue;
            }
            rows.push_back(i);
        }
        std::stable_sort(rows.begin(),rows.end(),[&](int a,int b){
            auto& x=db.items[a];auto& y=db.items[b];
            if(priority[a]!=priority[b]) return priority[a]>priority[b];
            if(recentOnly && x.recent!=y.recent) return x.recent>y.recent;
            if((x.address==q)!=(y.address==q)) return x.address==q;
            if(mode==1 && !onlyStars && x.group!=y.group) return x.group<y.group;
            return x.favorite>y.favorite;
        });
        if(!exact && !filtered() && !wanted.empty()){
            quick=Profile{}; quick.address=q;quick.name=q.substr(q.find(L'@')+1); rows.insert(rows.begin(),-1);
        }
    }
    void update(int keep=-2){
        error.clear();
        send(List,WM_SETREDRAW,FALSE);send(List,LB_RESETCONTENT);
        collectRows(text(ctl(Search)));
        int sel=0;
        for(int i=0;i<int(rows.size());++i){
            if(rows[i]==keep) sel=i;
            send(List,LB_ADDSTRING,0,LPARAM(row(i).name.c_str()));
            send(List,LB_SETITEMHEIGHT,i,px((mode==2?49:mode==1?47:36)+(section(i)?24:0)));
        }
        send(List,LB_SETCURSEL,sel); send(List,WM_SETREDRAW,TRUE);
        ShowWindow(ctl(List),rows.empty()?SW_HIDE:SW_SHOWNA);
        InvalidateRect(ctl(List),nullptr,TRUE);refreshDetails();
    }
    void syncOpen(std::vector<Str> snapshot){
        live=std::move(snapshot);
        opened.assign(db.items.size(),false);
        if(live.empty()) return;
        std::set<Str> ids(live.begin(),live.end());
        for(size_t i=0;i<db.items.size();++i){
            auto& p=db.items[i];
            opened[i]=ids.count(spaces::identity(p.name.empty()?p.address:p.name,p.address,p.auth,p.key))!=0;
        }
    }
    void fillCatalog(){
        std::set<Str> distinct;
        for(auto& p:db.items) for(auto& t:tokens(p.tags,L" ")) distinct.insert(t);
        tagOptions.assign(distinct.begin(),distinct.end());
        send(Tag,CB_RESETCONTENT);
        send(Tag,CB_ADDSTRING,0,LPARAM(L"Все теги"));
        for(auto& t:tagOptions) send(Tag,CB_ADDSTRING,0,LPARAM(t.c_str()));
        send(Tag,CB_SETCURSEL,0);
        syncOpen(ssh_live_profiles());
    }
    void clearFilters(){
        filter.clear();tag.clear();onlyStars=onlyOpen=recentOnly=false;env=0;
        if(mode) send(Groups,CB_SETCURSEL,0);
        if(mode==2){send(Environment,CB_SETCURSEL,0);send(Tag,CB_SETCURSEL,0);}
    }
    void refilter(){
        update(index());
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN);
    }
    void collectGroups(){
        groups.clear();
        for(auto& p:db.items) if(!p.group.empty()) groups.push_back(p.group);
        std::sort(groups.begin(),groups.end());groups.erase(std::unique(groups.begin(),groups.end()),groups.end());
    }
    void fillGroups(){
        send(Groups,CB_ADDSTRING,0,LPARAM(L"Все группы"));
        for(auto& g:groups) send(Groups,CB_ADDSTRING,0,LPARAM(g.c_str()));
        send(Groups,CB_SETCURSEL,0);
    }
    void refreshAfterImport(){
        // Keep the active manager and its controls alive while the preview unwinds.
        // The importing guard suppresses synchronous search/filter notifications.
        if(mode) send(Groups,CB_RESETCONTENT);
        collectGroups();
        if(mode) fillGroups();
        SetWindowText(ctl(Search),L"");
        if(mode==2) fillCatalog();
        clearFilters();update();
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_ERASE);
    }
    void build(int edit=-2,int keep=-2){
        building=true;
        bool restore=mode==2 && editing>=0 && edit==-2 && keep>=0;
        if(mode==2 && editing==-2 && edit>=0){
            catalogQuery=rawText(ctl(Search));
            catalogTop=int(send(List,LB_GETTOPINDEX));catalogRow=selection();
        }
        SendMessage(h,WM_SETREDRAW,FALSE,0);
        while(HWND c=GetWindow(h,GW_CHILD)) DestroyWindow(c);
        KillTimer(h,1);
        editing=edit;error.clear();
        if(editing!=-2){
            auto& profile=edit<0?quick:db.items[edit];
            withKey=profile.auth==2;production=profile.environment==prod;
            wide=ssh_wide_editor();
        }
        place();fonts();
        collectGroups();
        int w=width;
        button(Close,L"Закрыть",w-42,9,30);
        if(editing!=-2){
            const Profile& p=edit<0?quick:db.items[edit];
            color=p.color;favorite=p.favorite;
            if(edit>=0) button(Remove,L"Удалить",w-134,9,84);
            int len=w-margin-column;
            input(Name,p.name,column+8,firstRow+5,len-16,portableMode()?1024:96);
            input(Address,p.address,column+8,firstRow+pitch+5,len-16,512);
            input(Group,p.group,column+8,firstRow+2*pitch+5,len-16-(groups.empty()?0:pitch),portableMode()?1024:96);
            if(!groups.empty()) button(Groups,L"Группы",w-margin-30,firstRow+2*pitch,30);
            input(Tags,p.tags,column+8,firstRow+3*pitch+5,len-170,1024);
            combo(ProfileEnv,w-margin-152,firstRow+3*pitch,152);
            for(auto name:envNames) send(ProfileEnv,CB_ADDSTRING,0,LPARAM(name));
            send(ProfileEnv,CB_SETCURSEL,p.environment);
            combo(Auth,column,firstRow+4*pitch,len);
            for(auto m:methods){
                send(Auth,CB_ADDSTRING,0,LPARAM(m));
                if(portableMode()) break;
            }
            send(Auth,CB_SETCURSEL,p.auth);
            if(portableMode()) EnableWindow(ctl(Auth),FALSE);
            input(Key,p.key,column+8,firstRow+5*pitch+5,len-16-80,32767);
            button(Browse,L"Обзор…",w-margin-74,firstRow+5*pitch,74);
            HWND retry=child(Retry,L"BUTTON",L"Повторить вход через 10 с при обрыве",
                             BS_AUTOCHECKBOX,column,retryY(),len,retryHeight);
            SetWindowTheme(retry,L"",L"");
            retryTouched=false;
            send(Retry,BM_SETCHECK,p.consent.empty()?BST_UNCHECKED:BST_CHECKED);
            auto note=child(Note,L"EDIT",editorNote(p.note).c_str(),ES_MULTILINE|ES_WANTRETURN|ES_AUTOVSCROLL|WS_VSCROLL,0,0,len, noteHeight);
            SetWindowTheme(note,L"DarkMode_Explorer",nullptr);
            // Reserve room for CRLF plus one excess unit, so a long paste is
            // rejected on Save rather than silently accepted as a clipped note.
            send(Note,EM_SETLIMITTEXT,noteLimit*2+1);
            HWND guard=child(Guard,L"BUTTON",L"PROD: открывать в режиме «Только просмотр»",BS_AUTOCHECKBOX,0,0,len,retryHeight);
            SetWindowTheme(guard,L"",L"");
            send(Guard,BM_SETCHECK,p.guard?BST_CHECKED:BST_UNCHECKED);
            for(int i=0;i<int(std::size(colors));++i) button(Swatch+i,L"Цвет",0,0,30);
            button(Favorite,L"В избранном",0,0,130,32);
            button(Cancel,L"Отмена",0,0,84,32);
            button(Save,L"Сохранить",0,0,110,32);
            layoutEditor();
        }else{
            button(Import,L"Импорт…",w-220,9,82);
            button(Add,L"+ Новый",w-136,9,90);
            input(Search,restore?catalogQuery:Str{},46,56,w-105,512);
            if(mode){
                button(All,L"Все",13,94,49,27); button(Stars,L"Избранное",66,94,36,27);
                combo(Groups,109,93,std::min(w-122,215));
                fillGroups();
            }
            int top=listY();
            HWND list=child(List,L"LISTBOX",L"",WS_VSCROLL|LBS_NOTIFY|LBS_NOINTEGRALHEIGHT|LBS_OWNERDRAWVARIABLE|LBS_HASSTRINGS,8,top,split-16,height-top-51);
            SetWindowTheme(list,L"DarkMode_Explorer",nullptr);
            SetWindowSubclass(list,listProc,1,DWORD_PTR(this));
            if(mode==2){
                button(Recent,L"Недавние",0,0,94);
                button(ClearRecent,L"Очистить недавние",0,0,140);
                button(Details,L"Подробно",0,0,94);
                auto note=child(NoteView,L"EDIT",L"",ES_MULTILINE|ES_READONLY|ES_AUTOVSCROLL|WS_VSCROLL,0,0,200,40);
                SetWindowTheme(note,L"DarkMode_Explorer",nullptr);
                combo(Environment,0,0,148);
                for(auto name:envFilters) send(Environment,CB_ADDSTRING,0,LPARAM(name));
                for(int i=0;i<int(std::size(envFilters));++i) button(EnvFirst+i,envFilters[i],0,0,155,27);
                combo(Tag,0,0,144);
                button(OpenOnly,L"Только открытые",0,0,141,28);
                button(FilterLayout,L"Фильтры сверху",0,0,156,28);
                button(Connect,L"Подключиться",0,0,146,34);
                button(Edit,L"Изменить",0,0,103,34);
                fillCatalog();
            }
            int x=w-332;
            button(Palette,L"Палитра",x+8,height-38,74);
            button(Drawer,L"Панель",x+84,height-38,70);
            button(Catalog,L"Каталог",x+156,height-38,72);
            button(Preferred,L"Вид при открытии",x+230,height-38,94);
            if(restore){
                auto groupPos=filterPosition(groups,filter),tagPos=filterPosition(tagOptions,tag);
                if(!groupPos) filter.clear();
                if(!tagPos) tag.clear();
                send(Groups,CB_SETCURSEL,groupPos);send(Tag,CB_SETCURSEL,tagPos);send(Environment,CB_SETCURSEL,env);
            }else clearFilters();
            if(mode==2){layoutCatalog();SetTimer(h,1,400,nullptr);}
            update(keep);
            if(restore && index()!=keep){
                // A changed endpoint must not leave the old query selected as a quick login.
                clearFilters();SetWindowText(ctl(Search),L"");update(keep);
            }else if(restore && selection()==catalogRow && catalogTop>=0) send(List,LB_SETTOPINDEX,catalogTop);
        }
        building=false;SendMessage(h,WM_SETREDRAW,TRUE,0);
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_ERASE);
        SetFocus(ctl(edit==-2?Search:Name));
    }
    // Keep the search, native list and combo boxes alive across layout changes.
    void layoutCatalog(){
        int w=width, y=height-38;
        int topIndex=int(send(List,LB_GETTOPINDEX));
        auto move=[&](int id,int x,int top,int len,int ht=30){
            MoveWindow(ctl(id),px(x),px(top),px(len),px(ht),FALSE);
        };
        move(Close,w-42,9,30);move(Import,w-220,9,82);move(Add,w-136,9,90);
        move(Recent,w-418,9,94);move(Details,w-320,9,96);move(ClearRecent,174,y,140);
        move(Search,46,56,w-105,20);
        move(FilterLayout,10,y,159);
        SetWindowText(ctl(FilterLayout),!left?L"Фильтры: сверху":rail()?L"Фильтры: слева":L"Слева при расширении");
        move(Palette,w-324,y,74);move(Drawer,w-248,y,70);move(Catalog,w-176,y,72);move(Preferred,w-102,y,94);
        move(Edit,w-269,height-91,103,34);move(Connect,w-159,height-91,146,34);
        move(All,13,94,49,27);move(Stars,66,94,36,27);
        bool side=rail();
        bool choices=side && listY()+listHeight()>=415;
        if(!choices && GetFocus() && GetDlgCtrlID(GetFocus())>=EnvFirst && GetDlgCtrlID(GetFocus())<=EnvLast) SetFocus(ctl(Search));
        if(choices && GetFocus()==ctl(Environment)) SetFocus(ctl(Search));
        ShowWindow(ctl(Environment),choices?SW_HIDE:SW_SHOWNA);
        for(int id=EnvFirst;id<=EnvLast;++id){
            ShowWindow(ctl(id),choices?SW_SHOWNA:SW_HIDE);
            if(choices) move(id,13,172+(id-EnvFirst)*28,160,27);
        }
        if(side){
            move(Groups,13,132,160,230);
            if(!choices) move(Environment,13,169,160,230);
            int tagY=choices?348:206;
            move(Tag,13,tagY,160,230);move(OpenOnly,13,tagY+35,160,28);
        }else{
            int third=(w-109-142-18-13)/3;
            move(Groups,109,93,third,230);move(Environment,115+third,93,third,230);
            move(Tag,121+2*third,93,third,230);move(OpenOnly,w-155,94,142,28);
        }
        move(List,listX(),listY(),listWidth(),listHeight());
        move(NoteView,previewX()+9,previewY()+24,w-previewX()-26,height-previewY()-132);
        if(topIndex>=0 && !rows.empty()) send(List,LB_SETTOPINDEX,topIndex);
        RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN);
    }
    void tick(){
        if(building || importing || editing!=-2 || mode!=2 || IsIconic(owner)) return;
        RECT r{};GetClientRect(owner,&r);
        if(r.right!=ownerSize.cx || r.bottom!=ownerSize.cy){place();layoutCatalog();}
        auto now=ssh_live_profiles();
        bool changed=now!=live;
        if(!changed && !recentsDirty) return;
        if(changed) syncOpen(std::move(now));
        bool refresh=(changed && onlyOpen) || (recentsDirty && recentOnly);
        recentsDirty=false;
        if(refresh) refilter();else InvalidateRect(ctl(List),nullptr,FALSE);
    }
    // Reflow existing controls in place: layout changes must not reset the draft.
    void layoutEditor(){
        if(!building) place();
        for(int id:{Key,Browse,Retry}) ShowWindow(ctl(id),withKey?SW_SHOWNA:SW_HIDE);
        int len=width-margin-column;
        MoveWindow(ctl(Note),px(column+8),px(noteY()+4),px(len-16),px(noteHeight-8),FALSE);
        MoveWindow(ctl(Guard),px(column),px(guardY()),px(len),px(retryHeight),FALSE);
        ShowWindow(ctl(Guard),production?SW_SHOWNA:SW_HIDE);
        constexpr int gap=8, favoriteWidth=130;
        int right=width-margin, y=footerY(), colorEnd=wide?right-favoriteWidth-gap:right;
        for(int i=0;i<int(std::size(colors));++i){
            int x=column+MulDiv(i,colorEnd-column-30,int(std::size(colors))-1);
            MoveWindow(ctl(Swatch+i),px(x),px(optionsY()),px(30),px(30),FALSE);
        }
        int half=(right-margin-gap)/2;
        int cancelWidth=wide?half:84, saveWidth=wide?half:110;
        MoveWindow(ctl(Favorite),px(wide?right-favoriteWidth:margin),px(wide?optionsY():y),px(favoriteWidth),px(wide?30:32),FALSE);
        MoveWindow(ctl(Cancel),px(right-saveWidth-gap-cancelWidth),px(y),px(cancelWidth),px(32),FALSE);
        MoveWindow(ctl(Save),px(right-saveWidth),px(y),px(saveWidth),px(32),FALSE);
        if(!building) RedrawWindow(h,nullptr,nullptr,RDW_INVALIDATE|RDW_ALLCHILDREN|RDW_ERASE);
    }
    void drawItem(DRAWITEMSTRUCT& d){
        RECT r=d.rcItem; HDC dc=d.hDC;int id=d.CtlID;
        bool focus=d.itemState&ODS_FOCUS;
        if(id==List){
            if(d.itemID>=rows.size()) return;
            int i=d.itemID;
            Profile& p=row(i);
            box(dc,r,panel,panel);
            if(section(i)){
                RECT t=r;t.left+=px(10);t.bottom=t.top+px(24);
                label(dc,t,p.group.empty()?L"Без группы":p.group,captionFont,muted);r.top=t.bottom;
            }
            bool selected=d.itemState&ODS_SELECTED;
            int x=r.left+px(10),y=(r.top+r.bottom)/2;
            unsigned bg=selected?0x25394a:panel;
            box(dc,r,bg,selected&&focus?jade:bg,px(8));
            for(int dy:{-8,2}){
                RECT icon{x,y+px(dy),x+px(17),y+px(dy+6)};
                box(dc,icon,bg,colors[p.color],px(3));
                RECT dot{x+px(3),icon.top+px(2),x+px(6),icon.top+px(4)};box(dc,dot,colors[p.color],colors[p.color]);
            }
            RECT star=r;star.left=r.right-px(36);
            if(rows[i]>=0) label(dc,star,p.favorite?L"\uE735":L"\uE734",symbol,p.favorite?0xffce79:muted,DT_CENTER);
            r.left=x+px(27);r.right=star.left;
            RECT addr=r;
            if(mode==2){
                RECT state=r;state.left=state.right-px(97);state.bottom=y;
                bool liveRow=rows[i]>=0 && opened[rows[i]];
                label(dc,state,liveRow?L"● Открыта":L"Вход",captionFont,liveRow?jade:muted,DT_RIGHT);
                state.top=y;state.bottom=r.bottom;
                label(dc,state,lastLogin(p),captionFont,muted,DT_RIGHT);
                RECT environment=r;
                if(listWidth()<575){environment.right=state.left;environment.left=environment.right-px(102);}
                else {environment.left+=(state.left-r.left)*46/100;environment.right=environment.left+px(102);}
                label(dc,environment,envNames[p.environment],captionFont,envColors[p.environment]);
                if(listWidth()>=575){
                    RECT tags=r;tags.left=environment.right;tags.right=state.left-px(4);
                    label(dc,tags,displayTags(p.tags),captionFont,muted);
                }
                r.right=addr.right=environment.left-px(9);r.bottom=addr.top=y;
                label(dc,r,p.name,normal);label(dc,addr,p.address,captionFont,muted);
                return;
            }
            if(p.environment){
                RECT badge=r;badge.left=badge.right-px(84);
                label(dc,badge,p.environment==prod?L"PROD":envNames[p.environment],captionFont,envColors[p.environment],DT_RIGHT);
                addr.right=r.right=badge.left-px(4);
            }
            if(mode==1){r.bottom=y;addr.top=y;}
            else {r.right=r.left+(r.right-r.left)*45/100;addr.left=r.right+px(6);}
            label(dc,r,p.name,normal);label(dc,addr,p.address,captionFont,muted,mode==1?DT_LEFT:DT_RIGHT);
            return;
        }
        if(d.CtlType==ODT_COMBOBOX){
            unsigned bg=(d.itemState&ODS_SELECTED)?active:field;
            box(dc,r,bg,focus?jade:bg);r.left+=px(7);
            if(d.itemID!=UINT(-1)){
                auto n=SendMessage(d.hwndItem,CB_GETLBTEXTLEN,d.itemID,0);
                if(n>=0 && n<=32767){
                    Str value(size_t(n)+1,0);
                    SendMessage(d.hwndItem,CB_GETLBTEXT,d.itemID,LPARAM(value.data()));
                    label(dc,r,value,normal);
                }
            }
            return;
        }
        bool primary=id==Save || id==Connect;
        bool chosen=(id==Palette+mode)||(id==All&&!filtered())||(id==OpenOnly&&onlyOpen)||(id==EnvFirst+env)||
                    (id==Stars&&onlyStars)||(id==Favorite&&favorite)||(id==Recent&&recentOnly)||(id==Details&&detailed);
        bool hot=GetProp(d.hwndItem,L"JadeHover") || (d.itemState&(ODS_HOTLIGHT|ODS_SELECTED));
        box(dc,r,panel,panel);
        unsigned bg=primary?(hot?0x8df1cb:jade):hot?0x29364b:chosen?active:(id==Cancel||id==Browse)?0x222d40:panel;
        unsigned fg=primary?field:id==Remove?red:chosen||id==Add?jade:ink;
        box(dc,r,bg,focus?(primary?ink:jade):bg,px(8));
        if(id>=Swatch){
            int i=id-Swatch; InflateRect(&r,-px(5),-px(5));box(dc,r,colors[i],colors[i],px(22));
            if(i==color) label(dc,r,L"\uE73E",symbol,field,DT_CENTER);
        }else if(id==Close || id==Stars || id==Groups){
            label(dc,r,id==Close?L"\uE711":id==Groups?L"\uE70D":L"\uE735",symbol,id==Stars?0xffce79:muted,DT_CENTER);
        }else if(id==Preferred){
            label(dc,r,db.preferred==mode?L"По умолчанию":L"Сделать осн.",captionFont,db.preferred==mode?jade:muted,DT_CENTER);
        }else {
            Str title=text(d.hwndItem);
            if(id==Favorite) title=(favorite?L"★  ":L"☆  ")+title;
            if(id>=EnvFirst && id<=EnvLast){
                r.left+=px(10);
                label(dc,r,title,normal,id==EnvFirst?fg:envColors[envValues[id-EnvFirst]]);
            }else label(dc,r,title,(id>=Palette&&id<=Catalog)||id==FilterLayout||id==ClearRecent?captionFont:normal,fg,DT_CENTER);
        }
    }
    void paint(HDC dc){
        int w=width;
        box(dc,rect(0,0,w,height),panel,line);
        auto fieldBox=[&](int id,int x,int y,int len,int ht=34){
            bool focus=GetFocus()==ctl(id);
            box(dc,rect(x,y,len,ht),field,focus?jade:line,px(9));
        };
        if(editing!=-2){
            label(dc,rect(margin,8,w-160,32),editing<0?L"Новый сервер":L"Профиль SSH",heading);
            auto caption=[&](int y,LPCWSTR title){label(dc,rect(margin,y,column-margin-6,rowHeight),title,captionFont,muted);};
            int len=w-margin-column;
            caption(firstRow,L"Название");fieldBox(Name,column,firstRow,len,rowHeight);
            caption(firstRow+pitch,L"Адрес");fieldBox(Address,column,firstRow+pitch,len,rowHeight);
            caption(firstRow+2*pitch,L"Группа");fieldBox(Group,column,firstRow+2*pitch,len-(groups.empty()?0:pitch),rowHeight);
            caption(firstRow+3*pitch,L"Теги / среда");fieldBox(Tags,column,firstRow+3*pitch,len-160,rowHeight);
            caption(firstRow+4*pitch,L"Вход");
            if(withKey){caption(firstRow+5*pitch,L"Ключ");fieldBox(Key,column,firstRow+5*pitch,len-80,rowHeight);}
            int method=int(send(Auth,CB_GETCURSEL));
            LPCWSTR hint=portableMode()?L"Переносная папка: только автоматический вход без повтора.":
                         withKey?L"Сохранится только путь к закрытому ключу.":
                         method==1?L"Пароль запрашивается при входе и не сохраняется.":
                         method==3?L"Нужен запущенный SSH-агент с добавленным ключом.":L"Способ входа выберет OpenSSH.";
            int hintY=withKey?retryY()-19:noteY()-26;
            if(error.empty()) label(dc,rect(column,hintY,len,19),hint,captionFont,muted);
            else label(dc,rect(margin,hintY,w-2*margin,19),error,captionFont,red);
            caption(noteY(),L"Заметка");fieldBox(Note,column,noteY(),len,noteHeight);
            auto count=storedNote(rawText(ctl(Note))).size();
            label(dc,rect(margin,noteY()+24,column-margin-6,20),std::to_wstring(count)+L" / 512",captionFont,count>noteLimit?red:muted);
            label(dc,rect(margin,noteY()+43,column-margin-6,18),L"Без паролей",captionFont,muted);
            caption(optionsY(),L"Цвет");
            if(!wide) box(dc,rect(margin,footerY()-11,w-2*margin,1),line,line);
            return;
        }
        label(dc,rect(14,8,w-(mode==2?438:236),31),titles[mode],heading);
        fieldBox(Search,13,49,w-26);
        label(dc,rect(18,49,27,34),L"\uE721",symbol,muted,DT_CENTER);
        label(dc,rect(w-53,49,36,34),L"Esc",captionFont,muted,DT_CENTER);
        if(rows.empty()){
            int y=mode==2?listY()+24:mode?161:129;
            int x=listX()+6;
            label(dc,rect(x,y,w-x-14,28),recentOnly?L"Нет недавних подключений":db.items.empty()?L"Пока нет сохранённых серверов":L"Нет совпадений",normal,ink,DT_CENTER);
            label(dc,rect(x,y+28,w-x-14,26),filtered()?L"Нажмите «Все», чтобы сбросить фильтры.":L"Введите user@host или добавьте профиль.",captionFont,muted,DT_CENTER);
        }
        if(mode==2){
            if(rail()) box(dc,rect(181,94,1,height-196),line,line);
            box(dc,rect(1,height-99,w-2,1),line,line);
            if(index()!=-2){
                auto& p=row(selection());
                if(index()>=0){
                    int x=previewX(),y=previewY();
                    fieldBox(NoteView,x,y,w-x-8,height-y-102);
                    label(dc,rect(x+9,y+1,w-x-26,22),L"Заметка  ·  "+(p.name.empty()?p.address:p.name),captionFont,muted);
                }
                int groupX=p.guard?188:118;
                label(dc,rect(14,height-95,groupX-18,21),p.guard?L"PROD · Только просмотр":envNames[p.environment],captionFont,envColors[p.environment]);
                label(dc,rect(groupX,height-95,w-groupX-282,21),(p.group.empty()?Str(L"Без группы"):p.group)+L"  ·  "+methods[p.auth],captionFont,muted);
                label(dc,rect(14,height-75,w-296,23),p.address,normal);
            }
        }
        box(dc,rect(1,height-46,w-2,1),line,line);
        int countX=mode!=2?14:recentOnly?318:182;
        if(w-countX>410) label(dc,rect(countX,height-43,w-countX-336,40),mode?std::to_wstring(rows.size())+L" из "+std::to_wstring(db.items.size()):Str(L"↑ ↓  Выбор      Enter  Открыть"),captionFont,muted);
    }
    bool persist(Profiles items,int view){
        if(db.commit(std::move(items),view)) return true;
        MessageBox(h,portableMode()?L"Не сохранено. Проверьте переносную папку, длину полей и повторяющиеся адреса.":
                   L"Не удалось сохранить профили. Проверьте доступ к папке и откройте менеджер заново: файл мог измениться.",L"SSH",MB_OK|MB_ICONWARNING);
        return false;
    }
    void save(){
        Profile p;
        p.address=text(ctl(Address));p.name=text(ctl(Name));p.group=text(ctl(Group));
        p.color=color;p.favorite=favorite;p.auth=int(send(Auth,CB_GETCURSEL));
        p.environment=int(send(ProfileEnv,CB_GETCURSEL));
        p.note=storedNote(rawText(ctl(Note)));
        p.guard=p.environment==prod && send(Guard,BM_GETCHECK)==BST_CHECKED;
        if(!catalogOK(p)){
            error=L"Заметка: до 512 единиц UTF-16, без управляющих символов, кроме переноса строки.";
            SetFocus(ctl(Note));InvalidateRect(h,nullptr,FALSE);return;
        }
#ifdef VP_PORTABLE
        if(portableMode() && (p.auth!=0 || !settings::fieldOK(p.name,96) || !settings::fieldOK(p.group,64) || !settings::fieldOK(p.address,342))){
            error=L"Только авто. До 96 знаков в имени, 64 в группе и 342 в адресе.";
            InvalidateRect(h,nullptr,FALSE);return;
        }
#endif
        if(!normalizeTags(text(ctl(Tags)),p.tags)){
            error=L"До 12 тегов по 32 знака. Разделяйте пробелом или запятой.";
            SetFocus(ctl(Tags));InvalidateRect(h,nullptr,FALSE);return;
        }
        if(p.auth==2) p.key=text(ctl(Key));
        const Profile* previous=editing>=0?&db.items[editing]:nullptr;
        if(previous) p.recent=editedRecent(p,*previous);
        if(!editorRouteOK(p,previous)){
            error=p.auth==2?L"Проверьте адрес user@host:порт и путь к ключу.":L"Проверьте адрес. Пример: user@host:22";
            SetFocus(ctl(p.auth==2&&p.key.empty()?Key:Address));InvalidateRect(h,nullptr,FALSE);return;
        }
        if(p.name.empty() && !portableMode()) p.name=p.address.substr(p.address.find(L'@')+1,96);
        if(!setRetry(p,withKey && send(Retry,BM_GETCHECK)==BST_CHECKED,retryTouched?nullptr:previous)){
            error=L"Не удалось включить повторный вход.";
            InvalidateRect(h,nullptr,FALSE);return;
        }
        for(int j=0;j<int(db.items.size());++j){
            const auto& other=db.items[j];
            if(j!=editing && (!p.consent.empty() || !other.consent.empty()) && route(p)==route(other)){
                error=L"Для повторного входа задайте профилю уникальное имя.";
                InvalidateRect(h,nullptr,FALSE);return;
            }
        }
        auto next=db.items;int i=editing;
        if(i<0){i=0;next.insert(next.begin(),p);}else next[i]=p;
        if(persist(std::move(next),db.preferred)) build(-2,i);
    }
    void close(){HWND parent=owner; DestroyWindow(h);if(IsWindow(parent)){SetActiveWindow(parent);SetFocus(parent);}}
    void connect(){
        int i=index();
        if(i==-2) return;
        Profile p=i<0?quick:db.items[i];
        if(portableMode() && p.address.find(L'@')==Str::npos){
            MessageBox(h,L"Укажите логин в адресе профиля: user@host:порт.",L"SSH",MB_OK|MB_ICONINFORMATION);
            return;
        }
        // A quick result can also go stale if another window adds a guarded profile.
        Store current;
        if(!current.load(false) || !db.sameSnapshot(current)){
            MessageBox(h,L"Профили изменились или недоступны. Откройте менеджер заново.",L"SSH",MB_OK|MB_ICONWARNING);
            return;
        }
        if(ssh_open(owner,p.name.c_str(),p.address.c_str(),p.auth,p.key.c_str(),colors[p.color],i>=0) && h) close();
    }
    void toggle(int i){
        if(i<0) return;
        auto next=db.items;next[i].favorite=!next[i].favorite;
        if(persist(std::move(next),db.preferred)) update(i);
    }
    void resetRetry(){
        retryTouched=true;
        send(Retry,BM_SETCHECK,BST_UNCHECKED);
    }
    void action(int id,int code=0){
        if(building || importing) return;
        if(code==EN_SETFOCUS || code==EN_KILLFOCUS){InvalidateRect(h,nullptr,FALSE);return;}
        if(code==EN_CHANGE){
            InvalidateRect(ctl(id),nullptr,TRUE);
            if(id==Note){error.clear();InvalidateRect(h,nullptr,FALSE);}
            if(id==Search) update();
            if(id==Name || id==Address || id==Key) resetRetry();
            return;
        }
        if(id==List){
            if(code==LBN_SELCHANGE) refreshDetails();
            if(code==LBN_DBLCLK && mode==2) connect();
            return;
        }
        if(code==CBN_SELCHANGE){
            InvalidateRect(ctl(id),nullptr,FALSE);
            if(id==ProfileEnv){
                production=send(ProfileEnv,CB_GETCURSEL)==prod;
                if(!production) send(Guard,BM_SETCHECK,BST_UNCHECKED);
                layoutEditor();return;
            }
            if(id==Auth){
                error.clear();
                bool key=send(Auth,CB_GETCURSEL)==2;
                if(withKey!=key) resetRetry();
                withKey=key;layoutEditor();
            }
            if(id==Groups || id==Environment || id==Tag){
                int n=int(send(id,CB_GETCURSEL));
                if(id==Groups) filter=n>0?groups[n-1]:Str{};
                if(id==Environment) env=std::max(0,n);
                if(id==Tag) tag=n>0?tagOptions[n-1]:Str{};
                refilter();
            }
            return;
        }
        if(code) return;
        if(id==Close || id==Cancel){if(editing!=-2) build(-2,editing);else close();return;}
        if(editing!=-2){
            if(id>=Swatch && id<Swatch+int(std::size(colors))){InvalidateRect(ctl(Swatch+color),nullptr,FALSE);color=id-Swatch;InvalidateRect(ctl(id),nullptr,FALSE);}
            if(id==Retry){retryTouched=true;return;}
            if(id==Favorite){favorite=!favorite;InvalidateRect(ctl(id),nullptr,FALSE);}
            if(id==Groups){
                HMENU menu=CreatePopupMenu();int i=0;
                for(auto& g:groups) AppendMenu(menu,MF_STRING,++i,g.c_str());
                RECT r;GetWindowRect(ctl(Group),&r);
                int n=TrackPopupMenu(menu,TPM_RETURNCMD,r.left,r.bottom,0,h,nullptr);
                DestroyMenu(menu);if(n) SetWindowText(ctl(Group),groups[n-1].c_str());
            }
            if(id==Browse && !portableMode()){
                Str path(32768,0); OPENFILENAME of{};of.lStructSize=sizeof(of);of.hwndOwner=h;
                of.lpstrFile=path.data();of.nMaxFile=DWORD(path.size());of.lpstrTitle=L"Выберите закрытый ключ SSH";
                of.Flags=OFN_FILEMUSTEXIST|OFN_NOCHANGEDIR|OFN_DONTADDTORECENT|OFN_PATHMUSTEXIST;
                if(GetOpenFileName(&of)) SetWindowText(ctl(Key),path.c_str());
            }
            if(id==Save) save();
            if(id==Remove && editing>=0 && MessageBox(h,(L"Удалить профиль «"+db.items[editing].name+L"»?").c_str(),L"SSH",MB_YESNO|MB_DEFBUTTON2|MB_ICONWARNING)==IDYES){
                auto next=db.items;next.erase(next.begin()+editing);
                if(persist(std::move(next),db.preferred)) build();
            }
            return;
        }
        if(mode==2 && id>=EnvFirst && id<=EnvLast){
            env=id-EnvFirst;send(Environment,CB_SETCURSEL,env);refilter();return;
        }
        switch(id){
        case Details:if(mode==2){detailed=!detailed;layoutCatalog();}break;
        case Recent:if(mode==2){recentOnly=!recentOnly;refilter();}break;
        case ClearRecent:
            if(mode==2 && recentOnly && !rows.empty() && persist(withoutRecent(db.items),db.preferred)){
                SetFocus(ctl(Recent));refilter();
            }
            break;
        case FilterLayout:
            if(mode!=2) break;
            if(!writeChoice(catalogFile,left?"top\n":"left\n")){
                MessageBox(h,L"Не удалось сохранить расположение фильтров.",L"SSH",MB_OK|MB_ICONWARNING);return;
            }
            left=!left;layoutCatalog();break;
        case OpenOnly:if(mode==2){onlyOpen=!onlyOpen;refilter();}break;
        case Import:openImport();return;
        case Add:{
            quick=Profile{};Str query=text(ctl(Search));
            if(query.find_first_of(L"# ")==Str::npos) quick.address=query;
            quick.group=filter;build(-1);break;
        }
        case Edit:if(index()>=0) build(index());break;
        case Connect:connect();break;
        case All:
            clearFilters();SetWindowText(ctl(Search),L"");refilter();break;
        case Stars:onlyStars=!onlyStars;refilter();break;
        case Palette:case Catalog:case Drawer:mode=id-Palette;build();break;
        case Preferred:if(db.preferred!=mode && persist(db.items,mode)) InvalidateRect(ctl(id),nullptr,FALSE);break;
        }
        if(h && (id==Stars || id==All)) SetFocus(ctl(Search));
    }
};
// Only the desktop UI thread owns windows. No model or GDI resources until first invocation.
UI* ui=nullptr;
#include "ssh_import_ui.inl"

LRESULT CALLBACK listProc(HWND h,UINT msg,WPARAM wp,LPARAM lp,UINT_PTR,DWORD_PTR data){
    auto& u=*reinterpret_cast<UI*>(data);
    if(u.importing && (msg==WM_LBUTTONDOWN || msg==WM_LBUTTONDBLCLK)) return 0;
    if(msg==WM_LBUTTONDOWN || msg==WM_LBUTTONDBLCLK){
        LRESULT hit=SendMessage(h,LB_ITEMFROMPOINT,0,lp);int i=LOWORD(hit);
        if(HIWORD(hit) || i>=int(u.rows.size())) return 0;
        RECT r{};SendMessage(h,LB_GETITEMRECT,i,LPARAM(&r));
        if(GET_Y_LPARAM(lp)>=r.bottom || (u.section(i) && GET_Y_LPARAM(lp)<r.top+u.px(24))) return 0;
        if(GET_X_LPARAM(lp)>=r.right-u.px(36) && u.rows[i]>=0){if(msg==WM_LBUTTONDOWN)u.toggle(u.rows[i]);return 0;}
        SetFocus(h);SendMessage(h,LB_SETCURSEL,i,0);u.refreshDetails();
        if(u.mode!=2 || msg==WM_LBUTTONDBLCLK) u.connect();
        return 0;
    }
    return DefSubclassProc(h,msg,wp,lp);
}
LRESULT CALLBACK proc(HWND h,UINT msg,WPARAM wp,LPARAM lp){
    if(!ui) return DefWindowProc(h,msg,wp,lp);
    auto& u=*ui;
    switch(msg){
    case WM_TIMER:if(wp==1) u.tick();return 0;
    case WM_ERASEBKGND:return 1;
    case WM_PAINT:{PAINTSTRUCT ps;HDC dc=BeginPaint(h,&ps);if(u.normal)u.paint(dc);EndPaint(h,&ps);return 0;}
    case WM_CTLCOLORBTN:case WM_CTLCOLORSTATIC:
        if(GetDlgCtrlID(HWND(lp))==NoteView){
            SetTextColor(HDC(wp),rgb(ink));SetBkColor(HDC(wp),rgb(field));return LRESULT(u.dark);
        }
        if(GetDlgCtrlID(HWND(lp))!=Retry && GetDlgCtrlID(HWND(lp))!=Guard) break;
        SetTextColor(HDC(wp),rgb(ink));SetBkColor(HDC(wp),rgb(panel));
        SetDCBrushColor(HDC(wp),rgb(panel));return LRESULT(GetStockObject(DC_BRUSH));
    case WM_CTLCOLOREDIT:case WM_CTLCOLORLISTBOX:{
        HDC dc=HDC(wp);SetTextColor(dc,rgb(ink));SetBkColor(dc,rgb(field));
        if(GetDlgCtrlID(HWND(lp))==List){SetDCBrushColor(dc,rgb(panel));return LRESULT(GetStockObject(DC_BRUSH));}
        return LRESULT(u.dark);
    }
    case WM_MEASUREITEM:reinterpret_cast<MEASUREITEMSTRUCT*>(lp)->itemHeight=u.px(30);return TRUE;
    case WM_DRAWITEM:u.drawItem(*reinterpret_cast<DRAWITEMSTRUCT*>(lp));return TRUE;
    case WM_COMMAND:u.action(LOWORD(wp),HIWORD(wp));return 0;
    case WM_CLOSE:u.action(Close);return 0;
    case WM_NCDESTROY:
        for(auto f:{u.normal,u.captionFont,u.heading,u.symbol}) if(f) DeleteObject(f);
        DeleteObject(u.dark);delete ui;ui=nullptr;break;
    }
    return DefWindowProc(h,msg,wp,lp);
}
} // namespace

// Called on the desktop UI thread. A broken store is not an unlocked route.
extern "C" int ssh_catalog_flags(const wchar_t* name,const wchar_t* address,int auth,const wchar_t* key) try {
    Store db;
    if(!db.load(false)) return -1;
    int flags=0;
    for(const auto& p:db.items) if(p.environment==prod && matches(p,name,address,auth,key))
        flags|=p.guard?3:1; // legacy duplicate routes: keep the stronger protection
    return flags;
}catch(...){return -1;}

extern "C" void ssh_catalog_seen(const wchar_t* name,const wchar_t* address,int auth,const wchar_t* key) try {
    Store db;
    if(!(db.readable=db.load(false))) return;
    size_t index=db.items.size();
    for(size_t i=0;i<db.items.size();++i) if(matches(db.items[i],name,address,auth,key)){
        if(index!=db.items.size()) return; // no attribution for ambiguous identities
        index=i;
    }
    auto now=std::time(nullptr);
    if(index==db.items.size() || now<=0 || db.items[index].recent==now) return;
    // Advance a live manager's baseline only when it was identical before this
    // write. Never rebase an editor/import preview over someone else's changes.
    auto& target=ui && ui->db.sameSnapshot(db)?ui->db:db;
    auto next=target.items;next[index].recent=now;
    if(target.commit(std::move(next),target.preferred) && ui && &target==&ui->db) ui->recentsDirty=true;
}catch(...){/* Best effort: a failed timestamp must not interrupt SSH. */}

#ifdef VP_PORTABLE
char portable::readLog(){
    std::string value;
    return getChoice(L"log-highlight",value) && (value=="0" || value=="B")?value[0]:'A';
}
bool portable::writeLog(char value){
    return (value=='0' || value=='A' || value=='B') && writeChoice(L"log-highlight",std::string(1,value));
}
keys::Map keys::loadPortable(){
    settings::Data parsed;
    return settings::decode(portable::payload(),parsed)?parsed.shortcuts:defaults();
}
bool keys::savePortable(const Map& next){
    settings::Data parsed;
    if(!settings::decode(portable::payload(),parsed) || parsed.shortcuts!=current) return false;
    parsed.shortcuts=next;
    return settings::save(parsed);
}
bool portable_validate(const std::string& data){
    settings::Data parsed;
    return settings::decode(data,parsed);
}
bool portable_export(unsigned mask,std::string& data,Str& error){
    data.clear();
    error=L"Выберите данные для копии.";
    if(!(mask&13) || (mask&~15u)) return false;
    settings::Data source;
    error=L"Не удалось прочитать выбранные настройки. Проверьте данные SSH и горячие клавиши.";
    if(portable::active()){
        if(!settings::decode(portable::payload(),source)) return false;
    }else{
        if(mask&5){
            Store db;
            if(!db.load(false)) return false;
            source.hosts=std::move(db.items);
            source.view=db.preferred;
        }
        if((mask&4) && !settings::localAppearance(source)) return false;
        if((mask&8) && !keys::readLocal(source.shortcuts)) return false;
    }
    settings::Data copy;
    if(mask&4){
        copy.wide=source.wide;copy.left=source.left;copy.log=source.log;copy.view=source.view;
    }
    if(mask&8) copy.shortcuts=source.shortcuts;
    if(mask&1) for(const auto& item:source.hosts){
        Profile p;
        p.name=item.name;p.address=item.address;
        // A copy never includes notes or activity. A safety lock is not cosmetic.
        if(item.guard){p.environment=prod;p.guard=true;}
        if(mask&2){
            p.group=item.group;p.color=item.color;p.favorite=item.favorite;
            p.environment=item.environment;p.tags=item.tags;
        }
        copy.hosts.push_back(std::move(p));
    }
    error=L"Не удалось перенести данные. Проверьте длину полей, повторяющиеся адреса и сочетания клавиш.";
    if(!settings::encode(copy,data)) return false;
    error.clear();return true;
}
#endif

namespace spaces {
Text path(bool create) { return dataPath(L"workspaces.v1", create); }

Text identity(const Text& name, const Text& address, int auth, const Text& key) {
    HCRYPTPROV provider{};
    HCRYPTHASH hash{};
    if (!CryptAcquireContextW(&provider, nullptr, nullptr, PROV_RSA_AES, CRYPT_VERIFYCONTEXT)) return {};
    bool ok = CryptCreateHash(provider, CALG_SHA_256, 0, 0, &hash) != FALSE;
    // Null separators are unambiguous: profile fields reject embedded NUL.
    const Text method = std::to_wstring(auth);
    for (auto field : {&name, &address, &method, &key})
        ok = ok && CryptHashData(hash, reinterpret_cast<const BYTE*>(field->c_str()),
                                 DWORD((field->size() + 1) * sizeof(wchar_t)), 0);
    BYTE digest[32]{};
    DWORD size = sizeof(digest);
    ok = ok && CryptGetHashParam(hash, HP_HASHVAL, digest, &size, 0) && size == sizeof(digest);
    if (hash) CryptDestroyHash(hash);
    CryptReleaseContext(provider, 0);
    if (!ok) return {};
    Text result;
    constexpr auto hex = L"0123456789abcdef";
    for (auto b : digest) { result += hex[b >> 4]; result += hex[b & 15]; }
    return result;
}

static bool resolve(const Store& db, std::vector<Profile>& refs) {
    for (const auto& p : db.items) {
        if (std::none_of(refs.begin(), refs.end(), [&](const auto& ref){return ref.name == p.name;})) continue;
        const auto id = identity(p.name, p.address, p.auth, p.key);
        // Validate the address only. Accessing a key (possibly on a mapped drive)
        // is the job of ssh_new, after the user has reviewed the endpoints.
        if (id.empty() || !ssh_valid(p.address.c_str(), 1, L"")) continue;
        for (auto& ref : refs) if (ref.name == p.name && ref.id == id) {
            if (!ref.address.empty()) return false;
            ref.address = p.address; ref.auth = p.auth; ref.key = p.key; ref.color = colors[p.color];
        }
    }
    return true;
}
bool resolve(std::vector<Profile>& refs) {
    if (refs.empty()) return true;
    Store db;
    return db.load() && resolve(db, refs);
}

// Metadata only, in memory. A replacement at the same path, even with the
// same size and timestamp, must not inherit a running session's countdown.
static Text keyStamp(const Text& key) {
    if (key.size()<4 || GetDriveTypeW((key.substr(0,2)+L"\\").c_str())!=DRIVE_FIXED) return {};
    HANDLE f=CreateFileW(key.c_str(),FILE_READ_ATTRIBUTES,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
                         nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
    if (f==INVALID_HANDLE_VALUE) return {};
    BY_HANDLE_FILE_INFORMATION info{};
    bool ok=GetFileType(f)==FILE_TYPE_DISK && GetFileInformationByHandle(f,&info);
    CloseHandle(f);
    if (!ok || (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) ||
        !(info.nFileIndexLow || info.nFileIndexHigh)) return {};
    Text stamp;
    for (auto v : {info.dwVolumeSerialNumber,info.nFileIndexHigh,info.nFileIndexLow,
                   info.nFileSizeHigh,info.nFileSizeLow,info.ftLastWriteTime.dwHighDateTime,
                   info.ftLastWriteTime.dwLowDateTime}) stamp+=L":"+std::to_wstring(v);
    return stamp;
}
Text retryToken(const Text& id) {
    Store db;
    if (id.size() != 64 || !db.load(false)) return {};
    // Resolve against this same snapshot, never a second read after an edit.
    for (const auto& p : db.items) {
        if (p.consent.empty() || p.consent.compare(32, 64, id)) continue;
        std::vector<Profile> refs{{id, p.name}};
        if (!resolve(db, refs) || refs[0].auth != 2 || refs[0].key != p.key ||
            refs[0].address != p.address) return {};
        auto generation = p.consent.substr(0, 32);
        const auto stamp = keyStamp(p.key);
        return stamp.empty() ? Text{} : generation + stamp;
    }
    return {};
}
} // namespace spaces

bool ssh_wide_editor(){
    return readChoice(layoutFile,"wide\n");
}

void ssh_set_wide_editor(HWND owner,bool wide){
    if(!writeChoice(layoutFile,wide?"wide\n":"inline\n")){
        MessageBox(owner,L"Не удалось сохранить вид формы SSH. Проверьте доступ к папке настроек.",L"SSH",MB_OK|MB_ICONWARNING);
        return;
    }
    if(ui && ui->owner==owner && ui->editing!=-2){
        ui->wide=wide;
        ui->layoutEditor();
    }
}

extern "C" void ssh_manager(HWND owner,int mode){
    if(ui && ui->importing) return;
    if(ui && ui->owner!=owner) DestroyWindow(ui->h);
    bool fresh=!ui;
    if(fresh){
        WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=proc;
        wc.hCursor=LoadCursor(nullptr,IDC_ARROW);wc.lpszClassName=L"VulporynSSH";wc.style=CS_DROPSHADOW;
        if(!RegisterClass(&wc) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS) return;
        HWND h=CreateWindowEx(WS_EX_TOOLWINDOW,wc.lpszClassName,L"SSH-подключения",WS_POPUP|WS_CLIPCHILDREN,0,0,0,0,owner,nullptr,wc.hInstance,nullptr);
        if(!h) return;
        ui=new UI;ui->owner=owner;ui->h=h;ui->dark=CreateSolidBrush(rgb(field));ui->db.readable=ui->db.load();
        ui->left=readChoice(catalogFile,"left\n");
    }
    if(ui->editing==-2){ui->mode=mode>=0&&mode<=2?mode:ui->db.preferred;ui->build();}
    ShowWindow(ui->h,SW_SHOW);SetActiveWindow(ui->h);
    SetFocus(ui->ctl(ui->editing==-2?Search:Name));
    if(fresh && !ui->db.readable) MessageBox(ui->h,L"Не удалось прочитать профили SSH. Сохранение отключено. Проверьте файл ssh-profiles.v1.",L"SSH",MB_ICONWARNING);
}

extern "C" bool ssh_filter(MSG* m){
    if(ui && m && ui->importing) return import_ui::filter(*m);
    if(!ui || !m || (m->hwnd!=ui->h && !IsChild(ui->h,m->hwnd)) || (m->message!=WM_KEYDOWN && m->message!=WM_SYSKEYDOWN)) return false;
    auto& u=*ui;int id=GetDlgCtrlID(m->hwnd);int key=int(m->wParam);
    // A held activation/dismissal key must not reach the restored manager.
    if((m->lParam & (1L<<30)) && (key==VK_RETURN || key==VK_ESCAPE || (id==Import && key==VK_SPACE))) return true;
    if(key==VK_RETURN && id!=Import && u.editing==-2 && GetFocus()==u.ctl(Import)) return true;
    int bind=keys::find(keys::chord(*m));bool shift=GetKeyState(VK_SHIFT)<0;
    bool combo=id==Auth || id==ProfileEnv || id==Tag || id==Environment || (id==Groups && u.editing==-2);
    if(combo && SendMessage(m->hwnd,CB_GETDROPPEDSTATE,0,0)) return false;
    if(key==VK_ESCAPE){u.action(Close);return true;}
    if(key==VK_TAB && (bind<0 || (bind!=keys::Palette && bind!=keys::Library && bind<keys::NewProfile))){HWND next=GetNextDlgTabItem(u.h,m->hwnd,shift);if(next) SetFocus(next);return true;}
    if(bind==keys::SelectAll && (id==Search || id==Name || id==Address || id==Group || id==Tags || id==Key || id==Note || id==NoteView)){u.send(id,EM_SETSEL,0,-1);return true;}
    if(key==VK_RETURN){
        if(id==Note) return false;
        if(id==NoteView) return true;
        if(id==Retry || id==Guard){u.send(id,BM_CLICK);return true;}
        if(id==Tag || id==Environment || (id==Groups && u.editing==-2)) return true;
        if(!combo && id!=List && (GetWindowLong(m->hwnd,GWL_STYLE)&BS_TYPEMASK)==BS_OWNERDRAW) u.action(id);
        else if(u.editing!=-2) u.save();else u.connect();
        return true;
    }
    if(u.editing!=-2) return false;
    if(bind==keys::Palette||bind==keys::Library){u.action(bind==keys::Palette?Palette:Catalog);return true;}
    if(bind==keys::NewProfile){u.action(Add);return true;}
    if(bind==keys::EditProfile){u.action(Edit);return true;}
    if(id==List && bind==keys::Star){u.toggle(u.index());return true;}
    if(id==Search && (key==VK_UP || key==VK_DOWN)){
        if(!u.rows.empty()){
            int i=std::clamp(u.selection()+(key==VK_UP?-1:1),0,int(u.rows.size())-1);
            u.send(List,LB_SETCURSEL,i);u.refreshDetails();
        }
        return true;
    }
    return false;
}
