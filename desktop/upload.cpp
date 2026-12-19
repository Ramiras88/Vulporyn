// Vulporyn: synchronous C ABI, caller-thread callbacks, blocking I/O on a worker.
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#define NOMINMAX
#include <windows.h>
#include <wincrypt.h>
#include "resume.h"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <climits>
#include <condition_variable>
#include <filesystem>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace {
using W = std::wstring;
using S = std::string;
using U = unsigned long long;
using Args = const wchar_t* const*;
namespace fs = std::filesystem;
constexpr auto bad = L"Некорректные параметры загрузки.";
constexpr auto local = L"Не удалось прочитать файл или папку. Проверьте доступ и отсутствие точек повторной обработки.";
constexpr auto remote = L"Ошибка SFTP. Проверьте права доступа и свободное место.";
constexpr auto protocol = L"Недопустимый ответ сервера SFTP.";
constexpr auto connection = L"Соединение SFTP прервано. Проверьте вход и подтверждённый ключ сервера в known_hosts.";
constexpr auto startup = L"Не удалось запустить изолированный процесс OpenSSH.";
constexpr auto unsafePath = L"Путь недоступен, изменился или содержит символическую ссылку.";
void check(bool ok, const wchar_t* why = protocol) { if (!ok) throw why; }
struct Cancel {};
struct Handle {
    HANDLE h;
    explicit Handle(HANDLE value = nullptr) : h(value) {}
    Handle(const Handle&) = delete;
    Handle& operator=(const Handle&) = delete;
    explicit operator bool() const { return h && h != INVALID_HANDLE_VALUE; }
    void reset(){if(*this)CloseHandle(h);h=nullptr;}
    ~Handle() {reset();}
};
S utf(const W& w) {
    check(!w.empty() && w.size() <= 65535, bad);
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, w.data(), int(w.size()), nullptr, 0, nullptr, nullptr);
    check(n > 0, bad);
    S s(n, 0);
    check(WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, w.data(), int(w.size()), s.data(), n, nullptr, nullptr) == n, bad);
    return s;
}
W quote(const W& arg) {
    W out = L"\"";
    size_t slashes = 0;
    for (auto c : arg) {
        if (c == L'\\') { ++slashes; continue; }
        if (c == L'"') slashes = slashes * 2 + 1;
        out.append(slashes, L'\\'); slashes = 0; out += c;
    }
    return out.append(slashes * 2, L'\\') + L'"';
}
// Accept the trusted Target::config option grammar, not arbitrary remote commands.
W command(Args a, int n) {
    check(a && n >= 3, bad);
    for (int i=0; i<n; ++i) check(a[i] && *a[i], bad);
    check(fs::path(a[0]).is_absolute() && !_wcsicmp(fs::path(a[0]).filename().c_str(), L"ssh.exe") &&
          W(a[n-2]) == L"--" && a[n-1][0] != L'-', bad);
    W line = quote(a[0]) + L" -oGlobalKnownHostsFile=none -oVerifyHostKeyDNS=no";
    bool known = false;
    for (int i=1; i<n-2; ++i) {
        W opt = a[i];
        if (opt == L"-tt") continue;
        W val;
        if (opt.rfind(L"-o", 0)==0 && opt.size()>2) { val=opt.substr(2); opt=L"-o"; }
        else {
            check((opt==L"-o" || opt==L"-i" || opt==L"-p" || opt==L"-l" || opt==L"-F") && i+1<n-2, bad);
            val=a[++i];
        }
        if (opt==L"-F") check(val==L"none", bad);
        if (opt==L"-o") {
            W key=val.substr(0,val.find_first_of(L"= \t"));
            check(!key.empty(), bad);
            if (!_wcsicmp(key.c_str(),L"StrictHostKeyChecking")) continue;
            if (!_wcsicmp(key.c_str(),L"UserKnownHostsFile")) {
                check(!known && val.size()>key.size()+1, bad);
                W path=val.substr(key.size()+1);
                if (path.size()>=2 && path.front()==L'"' && path.back()==L'"') path=path.substr(1,path.size()-2);
                DWORD at=GetFileAttributesW(path.c_str());
                check(fs::path(path).is_absolute() && at!=INVALID_FILE_ATTRIBUTES && !(at&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)),
                      L"Сначала подтвердите ключ сервера при подключении SSH.");
                known=true;
            }
        }
        line+=L" "+opt+L" "+quote(val);
    }
    check(known,L"Не задан файл известных ключей SSH.");
    return line+L" -T -s -oStrictHostKeyChecking=yes -- "+quote(a[n-1])+L" sftp";
}
struct Less {
    bool operator()(const W& a,const W& b) const { return CompareStringOrdinal(a.c_str(),-1,b.c_str(),-1,TRUE)==CSTR_LESS_THAN; }
};
// Win32-OpenSSH's compatibility layer defaults to slow synchronous stdio
// even on overlapped handles. Match the private descriptor state emitted by
// the bundled sftp.exe (no extra fds, async stdin/out, sync stderr). Only
// opt in on the tested build; other versions keep ordinary anonymous pipes.
constexpr auto fdState=L"c28fc6f98a2c44abbbd89d6a3037d0d9_POSIX_FD_STATE";
bool asyncStdio(const wchar_t* exe) {
    struct Version {
        HMODULE dll=LoadLibraryExW(L"version.dll",nullptr,LOAD_LIBRARY_SEARCH_SYSTEM32);
        ~Version(){ if(dll) FreeLibrary(dll); }
    } v;
    if(!v.dll) return false;
    auto size=reinterpret_cast<decltype(&GetFileVersionInfoSizeW)>(GetProcAddress(v.dll,"GetFileVersionInfoSizeW"));
    auto load=reinterpret_cast<decltype(&GetFileVersionInfoW)>(GetProcAddress(v.dll,"GetFileVersionInfoW"));
    auto query=reinterpret_cast<decltype(&VerQueryValueW)>(GetProcAddress(v.dll,"VerQueryValueW"));
    if(!size || !load || !query) return false;
    DWORD unused=0, len=size(exe,&unused);
    if(!len || len>1024*1024) return false;
    std::vector<BYTE> data(len);
    void* info=nullptr; UINT bytes=0;
    if(!load(exe,0,len,data.data()) || !query(data.data(),L"\\",&info,&bytes) || bytes<sizeof(VS_FIXEDFILEINFO)) return false;
    auto version=static_cast<VS_FIXEDFILEINFO*>(info);
    return version->dwSignature==VS_FFI_SIGNATURE && version->dwFileVersionMS==MAKELONG(5,9) &&
           version->dwFileVersionLS==MAKELONG(5,6);
}
W tempName();
// Only the child ends are overlapped. A unique, local, single-instance pipe
// must be connected by us before either handle is handed to the worker.
void childPipe(Handle& parent,Handle& child,bool input,DWORD capacity,SECURITY_ATTRIBUTES& sa) {
    W name=LR"(\\.\pipe\)"+tempName();
    parent.h=CreateNamedPipeW(name.c_str(),FILE_FLAG_FIRST_PIPE_INSTANCE|(input?PIPE_ACCESS_OUTBOUND:PIPE_ACCESS_INBOUND),
        PIPE_TYPE_BYTE|PIPE_READMODE_BYTE|PIPE_WAIT|PIPE_REJECT_REMOTE_CLIENTS,1,input?capacity:0,input?0:capacity,0,nullptr);
    check(bool(parent),startup);
    child.h=CreateFileW(name.c_str(),input?GENERIC_READ:GENERIC_WRITE,0,&sa,OPEN_EXISTING,
                        FILE_FLAG_OVERLAPPED|SECURITY_SQOS_PRESENT|SECURITY_ANONYMOUS,nullptr);
    check(bool(child),startup);
}
W environment(Args env,int count,bool async) {
    check(count>=0 && (!count || env),bad);
    std::map<W,W,Less> vars;
    struct Block { LPWCH p=GetEnvironmentStringsW(); ~Block(){if(p) FreeEnvironmentStringsW(p);} } block;
    check(block.p!=nullptr,startup);
    auto add=[&](const W& v) {
        auto eq=v.find(L'=',1); check(eq!=W::npos,bad);
        vars[v.substr(0,eq)]=v;
    };
    for (auto p=block.p; *p; p+=wcslen(p)+1) add(p);
    for (int i=0;i<count;++i) { check(env[i] && *env[i] && *env[i]!=L'=',bad); add(env[i]); }
    vars.erase(fdState);
    if(async) add(W(fdState)+L"=AAAAAAICAwA=");
    W result;
    for (auto& pair:vars) { result+=pair.second; result+=L'\0'; }
    return result; // c_str adds the second NUL
}
struct State {
    continuation::Control* resume=continuation::current;
    void pause(continuation::Phase why,const W& src,const W& dst,U offset,U size) {
        using namespace continuation;
        if(!resume)throw connection;
        {
            std::lock_guard<std::mutex> guard(resume->mutex);
            resume->detail={src,dst,name,offset,size,done,files,previous,next};
        }
        resume->phase=why;
        while(resume->phase==why){
            poll();
            if(!resume->localSource && !resume->valid())throw Cancel{};
            Sleep(50);
        }
        poll();
        if(!resume->valid())throw Cancel{};
    }
    void progress(U n){std::lock_guard<std::mutex> guard(mu);bytes=n;}

    Handle job{CreateJobObjectW(nullptr,nullptr)};
    Handle source; // optional duplicate: interrupt a stalled READ without losing relay cleanup
    std::mutex callbacks;
    std::atomic<bool> stop{false};
    std::atomic<U> activity{GetTickCount64()};
    std::mutex mu;
    std::condition_variable cv;
    W name, question, previous,next;
    U bytes=0,total=0;
    int done=0,files=0,answer=0,result=2;
    bool finished=false,checkpoint=false;
    const wchar_t* message=L"Ошибка загрузки файлов.";
    void poll() { if (stop) throw Cancel{}; activity=GetTickCount64(); }
    // Give the caller one cancellable progress notification after staging,
    // even if the whole replacement took less than one watchdog period.
    void beforeReplace() {
        std::unique_lock<std::mutex> l(mu);
        poll(); checkpoint=true; cv.notify_one();
        cv.wait(l,[&]{return !checkpoint || stop.load();});
        poll();
    }
    int ask(const W& path) {
        std::unique_lock<std::mutex> l(mu);
        poll(); question=path; cv.notify_one();
        cv.wait(l,[&]{return question.empty() || stop.load();});
        poll(); if (!answer) throw Cancel{};
        return answer;
    }
};
struct Pipes {
    State& st;
    Handle input,output,process;
    explicit Pipes(State& state):st(state) {}
    Args args=nullptr,environmentArgs=nullptr;
    int count=0,environmentCount=0;
    void start(Args a,int n,Args env,int ec) {
        args=a;count=n;environmentArgs=env;environmentCount=ec;
        W line=command(a,n);
        bool async=asyncStdio(a[0]);
        W block=environment(env,ec,async);
        JOBOBJECT_EXTENDED_LIMIT_INFORMATION lim{};
        lim.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        check(st.job && SetInformationJobObject(st.job.h,JobObjectExtendedLimitInformation,&lim,sizeof(lim)),startup);
        SECURITY_ATTRIBUTES sa{sizeof(sa),nullptr,TRUE};
        Handle in,out,err(CreateFileW(L"NUL",GENERIC_WRITE,FILE_SHARE_READ|FILE_SHARE_WRITE,&sa,OPEN_EXISTING,0,nullptr));
        check(bool(err),startup);
        if(async) {
            childPipe(input,in,true,1024*1024,sa);
            childPipe(output,out,false,256*1024,sa);
        } else check(CreatePipe(&in.h,&input.h,&sa,1024*1024) && CreatePipe(&output.h,&out.h,&sa,256*1024) &&
              SetHandleInformation(input.h,HANDLE_FLAG_INHERIT,0) && SetHandleInformation(output.h,HANDLE_FLAG_INHERIT,0),startup);
        STARTUPINFOEXW si{};
        si.StartupInfo.cb=sizeof(si); si.StartupInfo.dwFlags=STARTF_USESTDHANDLES;
        si.StartupInfo.hStdInput=in.h; si.StartupInfo.hStdOutput=out.h; si.StartupInfo.hStdError=err.h;
        HANDLE list[]={in.h,out.h,err.h};
        SIZE_T size=0;
        InitializeProcThreadAttributeList(nullptr,1,0,&size);
        std::vector<unsigned char> data(size);
        si.lpAttributeList=reinterpret_cast<LPPROC_THREAD_ATTRIBUTE_LIST>(data.data());
        check(InitializeProcThreadAttributeList(si.lpAttributeList,1,0,&size)!=0,startup);
        struct Attr { LPPROC_THREAD_ATTRIBUTE_LIST p; ~Attr(){DeleteProcThreadAttributeList(p);} } attr{si.lpAttributeList};
        check(UpdateProcThreadAttribute(attr.p,0,PROC_THREAD_ATTRIBUTE_HANDLE_LIST,list,sizeof(list),nullptr,nullptr)!=0,startup);
        PROCESS_INFORMATION pi{};
        st.poll();
        check(CreateProcessW(a[0],line.data(),nullptr,nullptr,TRUE,CREATE_NO_WINDOW|CREATE_SUSPENDED|CREATE_UNICODE_ENVIRONMENT|EXTENDED_STARTUPINFO_PRESENT,
                             block.data(),nullptr,&si.StartupInfo,&pi)!=0,startup);
        Handle thread(pi.hThread); process.h=pi.hProcess;
        if (!AssignProcessToJobObject(st.job.h,process.h) || st.stop || ResumeThread(thread.h)==DWORD(-1)) {
            TerminateProcess(process.h,1); throw startup;
        }
    }
    ~Pipes() {
        if (process) { TerminateJobObject(st.job.h,1); WaitForSingleObject(process.h,1500); }
    }
    void io(bool send,char* p,DWORD len) {
        while(len) {
            DWORD n=0;
            BOOL ok=send ? WriteFile(input.h,p,len,&n,nullptr) : ReadFile(output.h,p,len,&n,nullptr);
            check(ok && n,connection); p+=n; len-=n; st.activity=GetTickCount64();
        }
    }
};

// v3 wire types. All strings (including handles) are length-prefixed binary data.
struct Packet {
    S s;
    size_t pos=0;
    Packet& byte(unsigned x) { s.push_back(char(x)); return *this; }
    Packet& num(unsigned x) { return byte(x>>24).byte(x>>16).byte(x>>8).byte(x); }
    Packet& str(const S& v) { num(unsigned(v.size())); s+=v; return *this; }
    unsigned get() { check(pos<s.size()); return static_cast<unsigned char>(s[pos++]); }
    unsigned number() { unsigned x=0; for(int i=0;i<4;++i) x=(x<<8)|get(); return x; }
    S text() { auto n=number(); check(n<=s.size()-pos); pos+=n; return s.substr(pos-n,n); }
};
constexpr unsigned STATUS=101, ATTRS=105, DIR=0040000, FILEMODE=0100000, LINK=0120000;
constexpr auto posixRename="posix-rename@openssh.com";
struct Metadata {
    unsigned mode=0;
    U size=0,mtime=0;
    bool sized=false,timed=false;
    U fileId=0;
    unsigned volume=0;
    unsigned access=0,uid=0,gid=0;
    bool owner=false;
    int kind() const { return mode==FILEMODE?0:mode==DIR?1:2; }
    bool regular() const { return mode==FILEMODE && sized && timed; }
    void verifySource(const Metadata& expected) const {
        check(mode==expected.mode && (mode==DIR || (sized && size==expected.size &&
              (!expected.timed || (timed && mtime==expected.mtime)))),unsafePath);
    }
    void require(const Metadata* original) const {
        if(!original) { check(!mode,unsafePath); return; }
        check(mode==original->mode && fileId==original->fileId && volume==original->volume &&
              (mode==DIR || (regular() && size==original->size && mtime==original->mtime)),
              L"Объект назначения изменился. Копирование остановлено.");
    }
};
Metadata attributes(Packet& p) {
    Metadata a;
    auto flags=p.number(); check(!(flags&~0x8000000fu));
    if(flags&1) { a.sized=true; a.size=U(p.number())<<32; a.size|=p.number(); }
    if(flags&2) { a.owner=true; a.uid=p.number(); a.gid=p.number(); }
    if(flags&4) { auto bits=p.number(); a.mode=bits&0170000; a.access=bits&07777; }
    if(flags&8) { p.number(); a.mtime=p.number(); a.timed=true; }
    if(flags&0x80000000u) for(auto n=p.number();n;--n) { p.text(); p.text(); }
    return a;
}
struct Sftp : Pipes {
    using Pipes::Pipes;
    unsigned seq=0;
    bool replace=false;
    void reconnect(bool source=false){
        st.poll();
        if(!st.resume || !st.resume->valid())throw Cancel{};
        if(process){TerminateProcess(process.h,1);WaitForSingleObject(process.h,1500);}
        process.reset();input.reset();output.reset();seq=0;replace=false;
        start(args,count,environmentArgs,environmentCount);
        if(source){
            std::lock_guard<std::mutex> guard(st.mu);st.source.reset();
            check(DuplicateHandle(GetCurrentProcess(),process.h,GetCurrentProcess(),&st.source.h,
                                  PROCESS_TERMINATE,FALSE,0)!=FALSE,startup);
        }
        init();
    }
    void send(Packet& p) {
        check(p.s.size()<=262144);
        Packet hdr; hdr.num(unsigned(p.s.size())); hdr.s+=p.s;
        io(true,hdr.s.data(),DWORD(hdr.s.size()));
    }
    Packet read() {
        Packet p; p.s.resize(4); io(false,p.s.data(),4);
        auto len=p.number(); check(len>=5 && len<=1024*1024); p.pos=0; p.s.resize(len); io(false,p.s.data(),len); return p;
    }
    void init() {
        Packet p; send(p.byte(1).num(3)); p=read();
        check(p.get()==2 && p.number()==3,L"Сервер не поддерживает SFTP версии 3.");
        bool advertised=false;
        while(p.pos<p.s.size()) {
            S key=p.text(), value=p.text();
            if(key==posixRename) { replace=!advertised && value=="1"; advertised=true; }
        }
    }
    Packet request(unsigned type,const S& arg) {
        Packet p; p.byte(type).num(++seq).str(arg); return p;
    }
    Packet reply(Packet& p) {
        send(p); auto r=read(); r.pos=1; check(r.number()==seq); return r;
    }
    void ok(Packet& p) {
        auto r=reply(p); check(r.s[0]==STATUS); check(r.number()==0,remote);
    }
    static Metadata statOf(Packet& r,bool missingOk) {
        if(missingOk && r.s[0]==STATUS) { check(r.number()==2,remote); return {}; }
        check(r.s[0]==ATTRS,remote); auto a=attributes(r); check(a.mode,unsafePath); return a;
    }
    unsigned type(const W& path,bool cleanup=false) {
        if(!cleanup) st.poll();
        auto q=request(7,utf(path)); auto r=reply(q); return statOf(r,true).mode;
    }
    // Batch read-only metadata requests. Drain every response, including when
    // a parent fails validation, before attempting any write or cleanup.
    struct Batch {
        static constexpr unsigned limit=12;
        Sftp& ftp;
        Packet data;
        unsigned count=0;
        bool full() const { return count==limit || data.s.size()>65536; }
        void append(unsigned type,const W& path) {
            auto q=ftp.request(type,utf(path));
            data.num(unsigned(q.s.size())); data.s+=q.s; ++count;
        }
        std::vector<Packet> exchange() {
            unsigned first=ftp.seq+1-count;
            ftp.io(true,data.s.data(),DWORD(data.s.size()));
            std::vector<Packet> responses(count);
            for(unsigned i=0;i<count;++i) {
                auto r=ftp.read(); r.pos=1; auto idx=r.number()-first;
                check(idx<count && responses[idx].s.empty()); responses[idx]=std::move(r);
            }
            data.s.clear(); count=0; return responses;
        }
    };
    Metadata verify(const W& dir,bool cleanup=false,const W* target=nullptr,const W* stage=nullptr,U size=0) {
        Batch batch{*this}; unsigned expected[Batch::limit]{};
        Metadata result;
        auto flush=[&]{
            auto responses=batch.exchange();
            for(size_t i=0;i<responses.size();++i) {
                auto a=statOf(responses[i],!expected[i]);
                if(!expected[i]) result=a;
                else check(a.mode==expected[i] && (a.mode!=FILEMODE || (a.sized && a.size==size)),unsafePath);
            }
        };
        auto append=[&](const W& path,unsigned required=DIR){
            if(!cleanup) st.poll();
            if(batch.full()) flush();
            expected[batch.count]=required; batch.append(7,path);
        };
        append(L"/");
        if(dir!=L"/")for(size_t i=1;;){auto end=dir.find(L'/',i);append(dir.substr(0,end));if(end==W::npos)break;i=end+1;}
        if(stage)append(*stage,FILEMODE);
        if(target)append(*target,0);
        flush();return result;
    }
    void mkdir(const W& path) {
        auto p=request(14,utf(path)); ok(p.num(4).num(0700));
    }
    S openStage(const S& tmp) {
        st.poll();
        auto open=request(3,tmp); // WRITE | CREAT | EXCL, owner-only
        auto r=reply(open.num(2|8|32).num(4).num(0600));
        check(r.s[0]==102,L"Не удалось создать временный файл SFTP.");
        S h=r.text(); check(h.size()<=256); return h;
    }
    void upload(Handle& file,const fs::path& path,BY_HANDLE_FILE_INFORMATION info,U size,
                const W& parent,const W& target,const Metadata* original);
    template<class Read,class Reset,class Release,class Publish>
    void resumable(const W& source,const W& parent,const W& target,U size,bool overwrite,
                   Read readSource,Reset reset,Release release,Publish publish);
    template<class Produce,class Validate>
    void uploadStream(const W& parent,const W& target,bool overwrite,Produce produce,Validate beforePublish,
                      W& stage,S h,bool& publishing);
};
Metadata inspect(Sftp& ftp,const W& path,bool missingOk=false) {
    ftp.st.poll(); auto q=ftp.request(7,utf(path)); auto r=ftp.reply(q);
    return Sftp::statOf(r,missingOk);
}
W tempName() {
    HCRYPTPROV prov=0;
    check(CryptAcquireContextW(&prov,nullptr,nullptr,PROV_RSA_FULL,CRYPT_VERIFYCONTEXT|CRYPT_SILENT)!=0,startup);
    BYTE random[16]; BOOL ok=CryptGenRandom(prov,sizeof(random),random); CryptReleaseContext(prov,0); check(ok!=0,startup);
    W name=L".vulporyn-";
    for(auto b:random) { constexpr auto hex=L"0123456789abcdef"; name+=hex[b>>4]; name+=hex[b&15]; }
    return name+L".part";
}
W join(const W& parent,const W& name) { return parent==L"/" ? parent+name : parent+L"/"+name; }
void validateLocal(const fs::path&);
// Reuse only the random stage created by this worker. Never search for partials
// by basename. An uncertain rename is not retryable, even on a fresh connection.
template<class Read,class Reset,class Release,class Publish>
void Sftp::resumable(const W& source,const W& parent,const W& target,U size,bool overwrite,
                     Read readSource,Reset reset,Release release,Publish publish){
    using namespace continuation;
    W stage;
    U baseline=st.bytes, offset=0;
    bool retry=false;
    for(;;){
        bool publishing=false;
        try {
            S h;
            if(retry){
                reconnect();
                bool fresh=false;
                if(!reset(false,size)){
                    st.pause(Changed,source,target,offset,size);
                    if(!st.resume->localSource || st.resume->phase!=Restart || overwrite)throw Cancel{};
                    U updated=0;
                    check(reset(true,updated),local);
                    {std::lock_guard<std::mutex> l(st.mu);
                     check(updated<=ULLONG_MAX-(st.total-size),local);st.total=st.total-size+updated;}
                    size=updated;offset=0;stage.clear();fresh=true;
                }
                // Never reuse an earlier overwrite consent across a disconnect.
                if(verify(parent,false,&target).mode || overwrite){
                    st.pause(Destination,source,target,offset,size);throw Cancel{};
                }
                if(!fresh){
                    auto meta=inspect(*this,stage,true);
                    check(meta.regular() && meta.size<=size,unsafePath);
                    auto open=request(3,utf(stage));auto r=reply(open.num(1|2).num(0)); // no create, no truncate
                    check(r.s[0]==102,remote);h=r.text();check(!h.empty() && h.size()<=256);
                    auto pin=[&]{
                        auto q=request(8,h);auto a=reply(q);statOf(a,false).require(&meta);
                        verify(parent);inspect(*this,stage).require(&meta);
                    };
                    pin();
                    offset=meta.size;
                    bool match=true;
                    // Compare every byte, including any unacknowledged writes, on
                    // the same SFTP handle used to continue. Bound memory per block.
                    struct Chunk {U pos;S data;};
                    std::map<unsigned,Chunk> reads;
                    auto requestChunk=[&](U pos,S data){
                        st.poll();auto q=request(5,h);
                        send(q.num(unsigned(pos>>32)).num(unsigned(pos)).num(unsigned(data.size())));
                        reads.emplace(seq,Chunk{pos,std::move(data)});
                    };
                    auto compare=[&]{
                        st.poll();auto a=read();check(a.get()==103,remote);
                        auto it=reads.find(a.number());check(it!=reads.end());
                        auto chunk=std::move(it->second);reads.erase(it);
                        auto block=a.text();check(!block.empty() && block.size()<=chunk.data.size() && a.pos==a.s.size());
                        if(memcmp(block.data(),chunk.data.data(),block.size()))match=false;
                        if(match && block.size()<chunk.data.size())
                            requestChunk(chunk.pos+block.size(),chunk.data.substr(block.size()));
                    };
                    readSource(0,offset,[&](U pos,const char* data,DWORD n){
                        if(!match)return;
                        requestChunk(pos,S(data,n));
                        if(reads.size()>=16)compare();
                    });
                    while(!reads.empty())compare();
                    pin();
                    if(!match){
                        auto q=request(4,h);ok(q);
                        st.pause(Damaged,source,target,offset,size);
                        if(st.resume->phase!=Restart)throw Cancel{};
                        // A substituted stage must not be deleted or truncated.
                        stage.clear();h.clear();offset=0;
                    }
                }
                if(verify(parent,false,&target).mode){st.pause(Destination,source,target,offset,size);throw Cancel{};}
                st.progress(baseline+offset);
                st.resume->phase=Idle;
            }
            uploadStream(parent,target,overwrite,[&](auto emit){readSource(offset,size,emit);},publish,stage,h,publishing);
            return;
        }catch(const wchar_t* error){
            if(error!=connection || publishing || !st.resume || stage.empty() || !size || st.stop)throw;
            release();
            offset=st.bytes-baseline;
            st.pause(Interrupted,source,target,offset,size);
            retry=true;
        }
    }
}
void Sftp::upload(Handle& file,const fs::path& path,BY_HANDLE_FILE_INFORMATION info,U size,
                  const W& parent,const W& target,const Metadata* original) {
    resumable(path.native(),parent,target,size,original!=nullptr,[&](U offset,U end,auto emit){
        LARGE_INTEGER pos{};pos.QuadPart=LONGLONG(offset);
        check(SetFilePointerEx(file.h,pos,nullptr,FILE_BEGIN)!=0,local);
        S data(32768,0);
        while(offset<end){
            st.poll();DWORD want=DWORD(std::min<U>(data.size(),end-offset)),got=0;
            check(ReadFile(file.h,data.data(),want,&got,nullptr) && got==want,local);
            emit(offset,data.data(),got);offset+=got;
        }
    },[&](bool restart,U& updated){
        validateLocal(path);
        file.h=CreateFileW(path.c_str(),GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,
                           FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_SEQUENTIAL_SCAN,nullptr);
        BY_HANDLE_FILE_INFORMATION now{};
        bool regular=file && GetFileType(file.h)==FILE_TYPE_DISK && GetFileInformationByHandle(file.h,&now) &&
            !(now.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT));
        if(restart && regular){
            info=now;size=updated=(U(now.nFileSizeHigh)<<32)|now.nFileSizeLow;return true;
        }
        bool unchanged=regular && now.dwVolumeSerialNumber==info.dwVolumeSerialNumber && now.nFileIndexHigh==info.nFileIndexHigh &&
            now.nFileIndexLow==info.nFileIndexLow && now.nFileSizeHigh==info.nFileSizeHigh &&
            now.nFileSizeLow==info.nFileSizeLow && !CompareFileTime(&now.ftLastWriteTime,&info.ftLastWriteTime);
        if(!unchanged)file.reset();
        return unchanged;
    },[&]{file.reset();},[&](const W& stage){
        if(original) {
            st.beforeReplace();
            verify(parent,false,nullptr,&stage,size);
            // A pipelined LSTAT could run before the stage check. Only a
            // replacement needs a separate final read of the approved file.
            inspect(*this,target).require(original);
        } else verify(parent,false,&target,&stage,size).require(nullptr);
    });
}
template<class Produce,class Validate>
void Sftp::uploadStream(const W& parent,const W& target,bool overwrite,Produce produce,Validate beforePublish,
                        W& stage,S h,bool& publishing) {
    check(!overwrite || replace,unsafePath);
    if(stage.empty()){
        auto fresh=join(parent,tempName());h=openStage(utf(fresh));stage=std::move(fresh);
    }
    S tmp=utf(stage);
    std::map<unsigned,DWORD> inflight;
    bool closed=false, aligned=true;
    auto ack=[&] {
        aligned=false;
        auto a=read(); check(a.get()==STATUS); auto it=inflight.find(a.number()); check(it!=inflight.end());
        auto n=it->second; inflight.erase(it); auto status=a.number(); aligned=true;
        check(status==0,remote);
        std::lock_guard<std::mutex> l(st.mu); st.bytes+=n;
    };
    try {
        produce([&](U offset,const char* data,DWORD got){
            auto p=request(6,h); p.num(unsigned(offset>>32)).num(unsigned(offset)).num(got); p.s.append(data,got);
            aligned=false; send(p); inflight.emplace(seq,got); aligned=true;
            if(inflight.size()>=16) ack();
        });
        while(!inflight.empty()) ack();
        auto close=request(4,h); closed=true; ok(close);
        beforePublish(stage);
        st.poll();
        publishing=true;
        if(overwrite) { auto p=request(200,posixRename); ok(p.str(tmp).str(utf(target))); }
        else { auto p=request(18,tmp); ok(p.str(utf(target))); }
    } catch(...) {
        try {throw;}catch(const wchar_t* e){if(e==connection && st.resume && !st.stop)throw;}catch(...){}
        // Drain outstanding statuses before CLOSE/REMOVE. Never unlink the destination.
        try {
            if(aligned) {
                while(!inflight.empty()) { try { ack(); } catch(...) { if(!aligned) throw; } }
                if(!closed) { auto p=request(4,h); reply(p); }
                // Even on cancellation, don't remove through a substituted parent
                // or touch a stage which is no longer an ordinary file.
                verify(parent,true);
                if(type(stage,true)==FILEMODE) { auto p=request(13,tmp); ok(p); }
            }
        } catch(...) {}
        throw;
    }
}

struct Entry { fs::path path; size_t parent; bool dir; U size; W destination; };
constexpr size_t root=size_t(-1);
void validateLocal(const fs::path& path) {
    auto current=path.root_path();
    for(auto& part:path.relative_path()) {
        check(part!=L"." && part!=L".." && part.native().find(L':')==W::npos,local);
        current/=part;
        auto attr=GetFileAttributesW(current.c_str());
        check(attr!=INVALID_FILE_ATTRIBUTES && !(attr&FILE_ATTRIBUTE_REPARSE_POINT),local);
    }
}
// On Windows a cold CreateFile can cost more than all the SFTP round trips
// for a tiny file. Overlap a bounded number of local opens with the previous
// transfer. Never read or retain data, locks or validation results here:
// the real open and all checks still run after conflict resolution.
struct ReadAhead {
    const std::vector<Entry>& entries;
    std::mutex mu;
    std::condition_variable cv;
    size_t next=0,end=0;
    bool quit=false;
    std::thread workers[2];
    explicit ReadAhead(const std::vector<Entry>& list):entries(list) {}
    void work() {
        for(;;) {
            std::unique_lock<std::mutex> lock(mu);
            cv.wait(lock,[&]{return quit || next<end;});
            if(quit) return;
            const auto& path=entries[next++].path;
            lock.unlock();
            try {
                if(path.native().size()<3 || path.native()[1]!=L':' || GetDriveTypeW(path.root_path().c_str())!=DRIVE_FIXED) continue;
                validateLocal(path);
                auto attr=GetFileAttributesW(path.c_str());
                if(attr & (FILE_ATTRIBUTE_OFFLINE|FILE_ATTRIBUTE_REPARSE_POINT|FILE_ATTRIBUTE_DIRECTORY|
                           FILE_ATTRIBUTE_RECALL_ON_OPEN|FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)) continue;
                Handle hint(CreateFileW(path.c_str(),GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
                                        nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_SEQUENTIAL_SCAN,nullptr));
            } catch(...) {} // best effort; never substitute for the authoritative open
        }
    }
    void schedule(size_t index) {
        constexpr U tinyLimit=32768;
        if(entries[index].size>tinyLimit) return;
        size_t limit=index+1;
        while(limit<entries.size() && limit-index<=8 && entries[limit].parent==entries[index].parent &&
              !entries[limit].dir && entries[limit].size<=tinyLimit) ++limit;
        if(limit==index+1) return;
        std::lock_guard<std::mutex> lock(mu);
        if(limit<=end) return;
        next=std::max(next,index+1); end=limit;
        for(auto& worker:workers) if(!worker.joinable()) {
            try { worker=std::thread([this]{work();}); } catch(...) { break; }
        }
        cv.notify_all();
    }
    ~ReadAhead() {
        { std::lock_guard<std::mutex> lock(mu); quit=true; }
        cv.notify_all();
        for(auto& worker:workers) if(worker.joinable()) {
            while(WaitForSingleObject(worker.native_handle(),50)==WAIT_TIMEOUT) CancelSynchronousIo(worker.native_handle());
            worker.join();
        }
    }
};
W remoteFolder(Sftp& ftp,const W& path);
int run(State& st,Args argv,int argc,Args env,int envc,Args paths,int count,const wchar_t* dest) {
    check(paths && count>0 && dest && *dest,bad);
    W base=dest;
    bool home=base==L"~" || base.rfind(L"~/",0)==0;
    if(home) base=base.size()==1 ? L"/" : base.substr(1);
    check(base.front()==L'/' && base.rfind(L"//",0)!=0,bad);
    while(base.size()>1 && base.back()==L'/') base.pop_back();
    check(base.find(L'\\')==W::npos && base.size()<32768,bad);
    for(size_t i=1;i<base.size();) {
        auto end=base.find(L'/',i); auto part=base.substr(i,end-i);
        check(!part.empty() && part!=L"." && part!=L"..",bad);
        if(end==W::npos) break;
        i=end+1;
    }
    std::vector<Entry> entries;
    bool partial=false;
    int files=0; U total=0;
    auto add=[&](fs::path p,size_t parent) {
        st.poll();
        auto attr=GetFileAttributesW(p.c_str()); check(attr!=INVALID_FILE_ATTRIBUTES,local);
        if(attr&FILE_ATTRIBUTE_REPARSE_POINT) { partial=true; return; }
        validateLocal(p);
        bool dir=(attr&FILE_ATTRIBUTE_DIRECTORY)!=0;
        U size=0;
        if(!dir) {
            check(files<INT_MAX && fs::is_regular_file(p),local);
            size=fs::file_size(p); check(size<=ULLONG_MAX-total,local); total+=size; ++files;
        }
        entries.push_back({std::move(p),parent,dir,size,{}});
    };
    for(int i=0;i<count;++i) {
        check(paths[i] && *paths[i],bad);
        fs::path p(paths[i]); p.make_preferred();
        check(p.is_absolute() && p.native().rfind(L"\\\\.\\",0)!=0,bad);
        if(!p.has_filename()) p=p.parent_path();
        check(p.has_filename() && p!=p.root_path(),bad);
        add(p,root);
    }
    for(size_t i=0;i<entries.size();++i) if(entries[i].dir) {
        auto path=entries[i].path; validateLocal(path);
        for(auto& e:fs::directory_iterator(path)) add(e.path(),i);
    }
    if(entries.empty()) return 3;
    { std::lock_guard<std::mutex> l(st.mu); st.total=total; st.files=files; }
    Sftp ftp(st); ftp.start(argv,argc,env,envc); ftp.init();
    if(home) base=remoteFolder(ftp,dest);
    ftp.verify(base);
    ReadAhead hints(entries);
    for(auto& e:entries) {
        st.poll();
        const W& parent=e.parent==root ? base : entries[e.parent].destination;
        if(parent.empty()) continue;
        W name=e.path.filename().native(),target=join(parent,name);
        { std::lock_guard<std::mutex> l(st.mu); st.name=name; }
        auto prior=ftp.verify(parent,false,&target);
        unsigned mode=prior.mode;
        if(mode==LINK) { partial=true; continue; }
        const Metadata* original=nullptr;
        if(mode && !(mode==DIR && e.dir)) {
            int answer=st.ask(target);
            if(answer==1) { partial=true; continue; }
            if(answer==3) {
                for(int i=2;;++i) {
                    check(i<=10000,remote);
                    W suffix=L" ("+std::to_wstring(i)+L")";
                    W alt=e.dir ? name+suffix : e.path.stem().native()+suffix+e.path.extension().native();
                    target=join(parent,alt); if(!ftp.type(target)) break;
                }
                mode=0;
            } else {
                check(answer==2 && !e.dir && prior.regular() && ftp.replace,
                      L"Безопасная замена недоступна: нужен обычный файл с размером и временем изменения и расширение posix-rename.");
                original=&prior;
            }
            ftp.verify(parent,false,&target).require(original);
        }
        if(e.dir) {
            if(!mode) ftp.mkdir(target);
            check(ftp.type(target)==DIR,unsafePath); e.destination=target; continue;
        }
        hints.schedule(size_t(&e-entries.data()));
        validateLocal(e.path);
        Handle f(CreateFileW(e.path.c_str(),GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_SEQUENTIAL_SCAN,nullptr));
        BY_HANDLE_FILE_INFORMATION info{};
        check(f && GetFileType(f.h)==FILE_TYPE_DISK && GetFileInformationByHandle(f.h,&info) &&
              !(info.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) &&
              ((U(info.nFileSizeHigh)<<32)|info.nFileSizeLow)==e.size,local);
        if(st.resume){
            auto after=std::find_if(entries.begin()+(&e-entries.data())+1,entries.end(),
                                    [](const Entry& x){return !x.dir;});
            st.next=after==entries.end()?W{}:after->path.filename().native();
        }
        ftp.upload(f,e.path,info,e.size,parent,target,original);
        if(st.resume)st.previous=name;
        std::lock_guard<std::mutex> l(st.mu); ++st.done;
    }
    return partial?3:0;
}
}

using ProgressFn=bool(*)(void*,U,U,int,int,const wchar_t*);
template<class Work>
static int monitored(Work work,void* ctx,ProgressFn progress,
    int(*conflict)(void*,const wchar_t*),wchar_t* error,int cap,bool browsing=false) {
    auto report=[&](const wchar_t* text) { if(error && cap>0) wcsncpy_s(error,size_t(cap),text,_TRUNCATE); };
    report(L"");
    try {
        if(progress && !progress(ctx,0,0,0,0,L"")) return 1;
        State st;
        std::thread worker([&] {
            try { st.result=work(st); }
            catch(Cancel&) { st.result=1; }
            catch(const wchar_t* msg) { st.message=msg; }
            catch(const fs::filesystem_error&) { st.message=local; }
            catch(...) {}
            std::lock_guard<std::mutex> l(st.mu); st.finished=true; st.cv.notify_one();
        });
        U deadline=0; bool timeout=false, failed=false;
        for(;;) {
            try {
                std::unique_lock<std::mutex> lock(st.mu);
                st.cv.wait_for(lock,std::chrono::milliseconds(80),[&]{return st.finished || (!st.stop && (st.checkpoint || !st.question.empty()));});
                bool finished=st.finished,checkpoint=st.checkpoint;
                if(!st.stop) {
                    W name=st.name, q=st.question;
                    U bytes=st.bytes,total=st.total; int done=st.done,files=st.files;
                    lock.unlock();
                    bool keep=true;
                    if(progress) {
                        std::lock_guard<std::mutex> guard(st.callbacks);
                        keep=progress(ctx,bytes,total,done,files,name.c_str());
                        if(browsing && !keep) st.stop=true;
                    }
                    if(finished) break;
                    timeout=GetTickCount64()>st.activity.load()+120000;
                    if(!keep || timeout) st.stop=true;
                    else if(checkpoint) {
                        lock.lock(); st.checkpoint=false; st.cv.notify_one();
                    } else if(!q.empty()) {
                        int answer=conflict?conflict(ctx,q.c_str()):0;
                        lock.lock(); st.answer=answer; st.question.clear(); st.activity=GetTickCount64(); st.cv.notify_one();
                    }
                } else if(finished) break;
            } catch(...) { failed=true; st.stop=true; }
            if(st.stop) {
                st.cv.notify_one();
                if(!deadline) {
                    deadline=GetTickCount64()+1200;
                    std::lock_guard<std::mutex> lock(st.mu);
                    if(st.source) TerminateProcess(st.source.h,1);
                }
                if(GetTickCount64()>=deadline) {
                    TerminateJobObject(st.job.h,1); CancelSynchronousIo(worker.native_handle());
                }
            }
        }
        worker.join();
        if(timeout) { report(L"Время ожидания SFTP истекло."); return 2; }
        if(failed) { report(L"Ошибка обработки уведомления о загрузке."); return 2; }
        if(st.stop) return 1;
        if(st.result==2) report(st.message);
        if(st.result==3) report(L"Некоторые файлы или ссылки пропущены.");
        return st.result;
    } catch(...) { report(L"Не удалось начать загрузку."); return 2; }
}

extern "C" int upload_run(Args argv,int argc,Args env,int envc,Args paths,int count,
    const wchar_t* dest,void* ctx,ProgressFn progress,int(*conflict)(void*,const wchar_t*),wchar_t* error,int cap) {
    return monitored([&](State& st){return run(st,argv,argc,env,envc,paths,count,dest);},
                     ctx,progress,conflict,error,cap);
}

#include "remote_engine.inl"
#include "edit_engine.inl"