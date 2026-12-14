// Included by upload.cpp. Use the same pinned SSH processes, job and watchdog.
#include <memory>
namespace {
using EntryFn=bool(*)(void*,const wchar_t*,U,int);
W decodeName(const S& s) {
    check(!s.empty() && s.size()<65536 && s.find('\0')==S::npos);
    W w(s.size(),0);
    int n=MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,s.data(),int(s.size()),w.data(),int(w.size()));
    check(n>0); w.resize(n); return w;
}
bool component(const W& name) {
    return !name.empty() && name!=L"." && name!=L".." && name.find_first_of(L"/\\")==W::npos &&
        std::none_of(name.begin(),name.end(),[](wchar_t c){return c<32 || c==127;});
}
W absoluteRemote(W path) {
    check(!path.empty() && path.front()==L'/' && path.size()<32768,unsafePath);
    while(path.size()>1 && path.back()==L'/') path.pop_back();
    for(size_t start=1;start<path.size();) {
        auto end=path.find(L'/',start);
        check(component(path.substr(start,end-start)),unsafePath);
        if(end==W::npos) break;
        start=end+1;
    }
    return path;
}
// Do not even query a child until its parent passed LSTAT. v3 cannot pin
// directories against concurrent substitutions between separate requests.
void directories(Sftp& ftp,const W& path) {
    check(ftp.type(L"/")==DIR,unsafePath);
    if(path!=L"/") for(size_t start=1;;) {
        auto end=path.find(L'/',start);
        check(ftp.type(path.substr(0,end))==DIR,unsafePath);
        if(end==W::npos) break;
        start=end+1;
    }
}
struct Metadata { unsigned mode=0; U size=0; bool sized=false; };
Metadata attributes(Packet& p) {
    Metadata a;
    auto flags=p.number(); check(!(flags&~0x8000000fu));
    if(flags&1) { a.sized=true; a.size=U(p.number())<<32; a.size|=p.number(); }
    if(flags&2) { p.number(); p.number(); }
    if(flags&4) a.mode=p.number()&0170000;
    if(flags&8) { p.number(); p.number(); }
    if(flags&0x80000000u) for(auto n=p.number();n;--n) { p.text(); p.text(); }
    return a;
}
Metadata inspect(Sftp& ftp,const W& path) {
    ftp.st.poll(); auto q=ftp.request(7,utf(path)); auto r=ftp.reply(q);
    check(r.s[0]==ATTRS,remote); auto a=attributes(r); check(a.mode,unsafePath); return a;
}
W homeDirectory(Sftp& ftp) {
    auto q=ftp.request(16,"."); auto r=ftp.reply(q);
    check(r.s[0]==104 && r.number()==1,remote);
    auto path=absoluteRemote(decodeName(r.text())); r.text(); attributes(r); return path;
}
S getHandle(Packet r) {
    check(r.s[0]==102,remote); auto h=r.text(); check(h.size()<=256); return h;
}
template<class Visit>
void enumerateRemote(Sftp& ftp,const W& path,Visit visit) {
    auto open=ftp.request(11,utf(path)); auto h=getHandle(ftp.reply(open));
    for(;;) {
        ftp.st.poll(); auto q=ftp.request(12,h); auto r=ftp.reply(q);
        if(r.s[0]==STATUS) { check(r.number()==1,remote); break; }
        check(r.s[0]==104); auto n=r.number(); check(n!=0);
        while(n--) {
            ftp.st.poll(); auto name=decodeName(r.text()); r.text(); auto a=attributes(r);
            if(name==L"." || name==L"..") continue;
            check(component(name),unsafePath);
            if(!a.mode || (a.mode==FILEMODE && !a.sized)) a=inspect(ftp,join(path,name));
            visit(name,a);
        }
        check(r.pos==r.s.size());
    }
    auto close=ftp.request(4,h); ftp.ok(close);
}

W parentOf(const W& path) { return path.substr(0,std::max<size_t>(1,path.rfind(L'/'))); }

// A response can arrive out of order or be shorter than requested. Pass its
// actual offset to the sink and retry only the unfilled suffix of that range.
template<class Emit>
void receive(Sftp& ftp,const W& path,U size,Emit emit) {
    directories(ftp,parentOf(path));
    check(ftp.type(path)==FILEMODE,unsafePath);
    auto open=ftp.request(3,utf(path)); auto h=getHandle(ftp.reply(open.num(1).num(0)));
    auto validate=[&]{
        auto q=ftp.request(8,h); auto r=ftp.reply(q); check(r.s[0]==ATTRS,remote);
        auto a=attributes(r); check(a.mode==FILEMODE && a.sized && a.size==size,unsafePath);
    };
    validate();
    struct Range { U offset; unsigned length; };
    std::map<unsigned,Range> pending;
    auto issue=[&](U offset,unsigned length) {
        ftp.st.poll(); auto q=ftp.request(5,h);
        ftp.send(q.num(unsigned(offset>>32)).num(unsigned(offset)).num(length));
        pending.emplace(ftp.seq,Range{offset,length});
    };
    U next=0;
    while(next<size || !pending.empty()) {
        while(next<size && pending.size()<16) {
            unsigned n=unsigned(std::min<U>(32768,size-next)); issue(next,n); next+=n;
        }
        ftp.st.poll(); auto r=ftp.read(); check(r.get()==103,remote);
        auto it=pending.find(r.number()); check(it!=pending.end());
        Range range=it->second; pending.erase(it);
        unsigned n=r.number(); check(n && n<=range.length && n==r.s.size()-r.pos);
        if(n<range.length) issue(range.offset+n,range.length-n);
        ftp.st.poll(); emit(range.offset,r.s.data()+r.pos,n);
    }
    validate(); auto close=ftp.request(4,h); ftp.ok(close);
}

// Win32 normalizes trailing spaces/dots and interprets DOS devices and ADS
// even below a normal directory. Validate each untrusted basename separately.
bool windowsName(const W& name) {
    if(!component(name) || name.size()>255 || name.back()==L'.' || name.back()==L' ' ||
       name.find_first_of(L"<>:\"|?*")!=W::npos) return false;
    W stem=name.substr(0,name.find(L'.'));
    while(!stem.empty() && stem.back()==L' ') stem.pop_back();
    for(auto& c:stem) if(c>=L'a' && c<=L'z') c-=32;
    if(stem==L"CON" || stem==L"PRN" || stem==L"AUX" || stem==L"NUL" || stem==L"CONIN$" ||
       stem==L"CONOUT$" || stem==L"CLOCK$") return false;
    return !(stem.size()==4 && (stem.substr(0,3)==L"COM" || stem.substr(0,3)==L"LPT") &&
             wcschr(L"0123456789¹²³",stem[3]));
}
constexpr auto diskError=L"Не удалось сохранить файл. Проверьте права доступа и свободное место.";
// Hold every parent without FILE_SHARE_DELETE until the new file is published.
struct Parents {
    std::vector<std::unique_ptr<Handle>> locks;
    explicit Parents(const W& path) {
        fs::path p(path); auto current=p.root_path();
        check(p.is_absolute() && current.native().size()==3 && current.native()[1]==L':',unsafePath);
        auto pin=[&]{
            auto h=std::make_unique<Handle>(CreateFileW(current.c_str(),FILE_READ_ATTRIBUTES,
                FILE_SHARE_READ|FILE_SHARE_WRITE,nullptr,OPEN_EXISTING,
                FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS,nullptr));
            BY_HANDLE_FILE_INFORMATION info{};
            check(*h && GetFileInformationByHandle(h->h,&info) && (info.dwFileAttributes&FILE_ATTRIBUTE_DIRECTORY) &&
                  !(info.dwFileAttributes&FILE_ATTRIBUTE_REPARSE_POINT),unsafePath);
            locks.push_back(std::move(h));
        };
        pin();
        for(const auto& part:p.relative_path()) {
            if(part.empty()) continue;
            check(windowsName(part.native()),unsafePath); current/=part; pin();
        }
    }
};
struct LocalSink {
    W base;
    explicit LocalSink(const W& dest) {
        fs::path p(dest); p.make_preferred();
        if(!p.has_filename()) p=p.parent_path();
        base=p.native(); Parents validate(base);
    }
    W child(const W& parent,const W& name) {
        check(windowsName(name),unsafePath); return (fs::path(parent)/name).native();
    }
    bool put(Sftp& from,const W& source,U size,bool dir,const W& parent,const W& target) {
        Parents guard(parent);
        auto attr=GetFileAttributesW(target.c_str());
        if(attr!=INVALID_FILE_ATTRIBUTES)
            return dir && (attr&FILE_ATTRIBUTE_DIRECTORY) && !(attr&FILE_ATTRIBUTE_REPARSE_POINT);
        check(GetLastError()==ERROR_FILE_NOT_FOUND,diskError);
        if(dir) { check(CreateDirectoryW(target.c_str(),nullptr)!=0,diskError); return true; }
        auto tmp=child(parent,tempName());
        Handle file(CreateFileW(tmp.c_str(),GENERIC_WRITE|DELETE,0,nullptr,CREATE_NEW,FILE_FLAG_OPEN_REPARSE_POINT,nullptr));
        check(bool(file),diskError);
        try {
            receive(from,source,size,[&](U offset,const char* data,unsigned n){
                LARGE_INTEGER pos; pos.QuadPart=LONGLONG(offset); DWORD written=0;
                check(SetFilePointerEx(file.h,pos,nullptr,FILE_BEGIN) && WriteFile(file.h,data,n,&written,nullptr) && written==n,diskError);
                std::lock_guard<std::mutex> l(from.st.mu); from.st.bytes+=n;
            });
            // Rename this handle only, never replace an existing target.
            check(target.size()<32768,unsafePath);
            DWORD bytes=DWORD(target.size()*sizeof(wchar_t));
            std::vector<BYTE> buffer(sizeof(FILE_RENAME_INFO)+bytes);
            auto info=reinterpret_cast<FILE_RENAME_INFO*>(buffer.data());
            info->ReplaceIfExists=FALSE; info->FileNameLength=bytes;
            memcpy(info->FileName,target.c_str(),bytes);
            from.st.poll();
            check(SetFileInformationByHandle(file.h,FileRenameInfo,info,DWORD(buffer.size()))!=0,diskError);
        } catch(...) {
            FILE_DISPOSITION_INFO discard{TRUE};
            SetFileInformationByHandle(file.h,FileDispositionInfo,&discard,sizeof(discard)); throw;
        }
        return true;
    }
};

struct RelaySink {
    W base;
    Sftp& to;
    W child(const W& parent,const W& name) { return join(parent,name); }
    bool put(Sftp& from,const W& source,U size,bool dir,const W& parent,const W& target) {
        directories(to,parent);
        unsigned mode=to.type(target);
        if(mode) return dir && mode==DIR;
        if(dir) { to.mkdir(target); check(to.type(target)==DIR,unsafePath); }
        else to.uploadStream(parent,target,false,[&](auto emit){ receive(from,source,size,emit); });
        return true;
    }
};

// Snapshot names before creating anything: a relay may point back into its
// source tree. No file contents are buffered here.
template<class Sink>
int copyTree(Sftp& from,Args paths,int count,Sink& sink) {
    struct Item { W source,name,target; size_t parent; bool dir; U size; };
    std::vector<Item> items;
    auto& st=from.st; bool partial=false; U total=0; int files=0;
    size_t nameBudget=64*1024*1024; // UTF-16 units, independent of file sizes
    auto add=[&](const W& path,const W& name,size_t parent,Metadata a){
        check(path.size()<32768 && items.size()<1000000,unsafePath);
        if(a.mode!=FILEMODE && a.mode!=DIR) { partial=true; return; }
        // Validate the entire destination namespace before making any changes.
        W target=sink.child(parent==root?sink.base:items[parent].target,name);
        size_t cost=path.size()+name.size()+target.size();
        check(target.size()<32768 && cost<=nameBudget,unsafePath); nameBudget-=cost;
        if(a.mode==FILEMODE) {
            check(a.sized && a.size<=LLONG_MAX && a.size<=ULLONG_MAX-total);
            total+=a.size; ++files;
        }
        items.push_back({path,name,std::move(target),parent,a.mode==DIR,a.size});
    };
    for(int i=0;i<count;++i) {
        check(paths && paths[i],bad); W path=absoluteRemote(paths[i]); check(path!=L"/",bad);
        directories(from,parentOf(path));
        add(path,path.substr(path.rfind(L'/')+1),root,inspect(from,path));
    }
    for(size_t i=0;i<items.size();++i) if(items[i].dir) {
        W path=items[i].source;
        directories(from,path);
        enumerateRemote(from,path,[&](const W& name,Metadata a){ add(join(path,name),name,i,a); });
    }
    { std::lock_guard<std::mutex> l(st.mu); st.total=total; st.files=files; }
    for(auto& item:items) {
        st.poll(); const W& parent=item.parent==root?sink.base:items[item.parent].target;
        if(parent.empty()) { item.target.clear(); continue; }
        { std::lock_guard<std::mutex> l(st.mu); st.name=item.name; }
        if(!sink.put(from,item.source,item.size,item.dir,parent,item.target)) {
            item.target.clear(); partial=true; continue;
        }
        if(!item.dir) { std::lock_guard<std::mutex> l(st.mu); ++st.done; }
    }
    return partial?3:0;
}
}

extern "C" int remote_run(Args src,int nsrc,Args env,int nenv,Args dst,int ndst,Args denv,int ndenv,
    Args paths,int count,const wchar_t* dest,void* ctx,ProgressFn progress,EntryFn entry,wchar_t* error,int cap) {
    return monitored([&](State& st){
        check(dest && *dest && count>=0 && ndst>=0,bad);
        Sftp from(st); from.start(src,nsrc,env,nenv);
        {
            std::lock_guard<std::mutex> lock(st.mu);
            st.poll();
            check(DuplicateHandle(GetCurrentProcess(),from.process.h,GetCurrentProcess(),&st.source.h,
                                  PROCESS_TERMINATE,FALSE,0)!=0,startup);
        }
        from.init();
        if(count && !ndst) { LocalSink sink(dest); return copyTree(from,paths,count,sink); }
        if(count) {
            Sftp to(st); RelaySink sink{absoluteRemote(dest),to};
            to.start(dst,ndst,denv,ndenv); to.init(); directories(to,sink.base);
            return copyTree(from,paths,count,sink);
        }
        check(entry!=nullptr,bad);
        W path=W(dest)==L"." ? homeDirectory(from) : absoluteRemote(dest);
        directories(from,path);
        auto notify=[&](const W& name,U size,int kind){
            std::lock_guard<std::mutex> guard(st.callbacks);
            st.poll(); if(!entry(ctx,name.c_str(),size,kind)) throw Cancel{};
        };
        notify(path,0,3);
        enumerateRemote(from,path,[&](const W& name,Metadata a){
            int kind=a.mode==FILEMODE?0:a.mode==DIR?1:2;
            notify(name,kind==0?a.size:0,kind);
        });
        return 0;
    },ctx,progress,nullptr,error,cap,true);
}
