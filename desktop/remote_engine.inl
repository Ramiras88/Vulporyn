// Included by upload.cpp. Use the same pinned SSH processes, job and watchdog.
#include <memory>
#include <set>
#include <type_traits>
namespace {
using EntryFn=bool(*)(void*,const wchar_t*,U,int);
using ResolveFn=int(*)(void*,const wchar_t*,int,int,U,U,bool);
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
bool directories(Sftp& ftp,const W& path,size_t requiredPrefix=W::npos) {
    check(ftp.type(L"/")==DIR,unsafePath);
    if(path!=L"/") for(size_t start=1;;) {
        auto end=path.find(L'/',start);
        auto part=path.substr(0,end);
        auto mode=ftp.type(part);
        if(!mode && part.size()>requiredPrefix) return false;
        check(mode==DIR,unsafePath);
        if(end==W::npos) break;
        start=end+1;
    }
    return true;
}
W canonicalReply(Packet& r) {
    check(r.s[0]==104 && r.number()==1,remote);
    auto path=absoluteRemote(decodeName(r.text())); r.text(); attributes(r); return path;
}
W canonicalPath(Sftp& ftp,const W& name) {
    ftp.st.poll(); auto q=ftp.request(16,utf(name)); auto r=ftp.reply(q);
    return canonicalReply(r);
}
// Only REALPATH(".") supplies the SFTP home. Never resolve a user-provided
// suffix through REALPATH: LSTAT must still see every symlink in that path.
W remoteFolder(Sftp& ftp,const W& path) {
    if(path==L"~" || path==L"~/")return canonicalPath(ftp,L".");
    if(path.rfind(L"~/",0)!=0)return absoluteRemote(path);
    check(path[2]!=L'/',unsafePath);
    W suffix=absoluteRemote(path.substr(1));
    return absoluteRemote(join(canonicalPath(ftp,L"."),suffix.substr(1)));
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
void receive(Sftp& ftp,const W& path,const Metadata& expected,Emit emit,U begin=0,U end=ULLONG_MAX) {
    U size=std::min(expected.size,end);check(begin<=size);
    directories(ftp,parentOf(path));
    inspect(ftp,path).verifySource(expected);
    auto open=ftp.request(3,utf(path)); auto h=getHandle(ftp.reply(open.num(1).num(0)));
    auto validate=[&]{
        auto q=ftp.request(8,h); auto r=ftp.reply(q); check(r.s[0]==ATTRS,remote);
        attributes(r).verifySource(expected);
    };
    validate();
    struct Range { U offset; unsigned length; };
    std::map<unsigned,Range> pending;
    auto issue=[&](U offset,unsigned length) {
        ftp.st.poll(); auto q=ftp.request(5,h);
        ftp.send(q.num(unsigned(offset>>32)).num(unsigned(offset)).num(length));
        pending.emplace(ftp.seq,Range{offset,length});
    };
    U next=begin;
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
    using Order=Less;
    size_t units(const W& name) { return name.size(); }
    W base;
    explicit LocalSink(const W& dest) {
        fs::path p(dest); p.make_preferred();
        if(!p.has_filename()) p=p.parent_path();
        base=p.native(); Parents validate(base);
    }
    W child(const W& parent,const W& name) {
        check(windowsName(name),unsafePath); return (fs::path(parent)/name).native();
    }
    bool canReplace() const { return true; }
    Metadata lookup(const W& parent,const W& target) {
        Parents guard(parent);
        Handle f(CreateFileW(target.c_str(),FILE_READ_ATTRIBUTES,FILE_SHARE_READ|FILE_SHARE_WRITE|FILE_SHARE_DELETE,
            nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS,nullptr));
        if(!f) { check(GetLastError()==ERROR_FILE_NOT_FOUND,diskError); return {}; }
        BY_HANDLE_FILE_INFORMATION info{};
        check(GetFileInformationByHandle(f.h,&info)!=0,diskError);
        if(info.dwFileAttributes&FILE_ATTRIBUTE_REPARSE_POINT) return {LINK};
        // Never authorize an 8.3 or case alias as if it were the shown name.
        W canonical(target.size()+1,0);
        DWORD n=GetFinalPathNameByHandleW(f.h,canonical.data(),DWORD(canonical.size()),VOLUME_NAME_NONE);
        if(!n || n>=canonical.size()) return {LINK};
        canonical.resize(n);
        if(fs::path(canonical).filename()!=fs::path(target).filename()) return {LINK};
        bool dir=bool(info.dwFileAttributes&FILE_ATTRIBUTE_DIRECTORY);
        if(!dir && (GetFileType(f.h)!=FILE_TYPE_DISK || info.nNumberOfLinks!=1)) return {LINK};
        return {dir?DIR:FILEMODE,(U(info.nFileSizeHigh)<<32)|info.nFileSizeLow,
            (U(info.ftLastWriteTime.dwHighDateTime)<<32)|info.ftLastWriteTime.dwLowDateTime,true,true,
            (U(info.nFileIndexHigh)<<32)|info.nFileIndexLow,info.dwVolumeSerialNumber};
    }
    void put(Sftp& from,const W& source,const Metadata& incoming,const W& parent,const W& target,const Metadata* original) {
        Parents guard(parent);
        lookup(parent,target).require(original);
        if(incoming.mode==DIR) { check(CreateDirectoryW(target.c_str(),nullptr)!=0,diskError); return; }
        auto tmp=child(parent,tempName());
        Handle file(CreateFileW(tmp.c_str(),GENERIC_READ|GENERIC_WRITE|DELETE,0,nullptr,CREATE_NEW,FILE_FLAG_OPEN_REPARSE_POINT,nullptr));
        check(bool(file),diskError);
        try {
            using namespace continuation;
            U baseline=from.st.bytes,offset=0;
            bool retry=false;
            for(;;){
                try{
                    if(retry){
                        from.reconnect(true);
                        directories(from,parentOf(source));
                        auto meta=inspect(from,source,true);
                        if(!incoming.regular() || !meta.regular() || meta.size!=incoming.size || meta.mtime!=incoming.mtime){
                            from.st.pause(Changed,source,target,offset,incoming.size);throw Cancel{};
                        }
                        if(original || lookup(parent,target).mode){
                            from.st.pause(Destination,source,target,offset,incoming.size);throw Cancel{};
                        }
                        bool match=true;
                        receive(from,source,incoming,[&](U pos,const char* data,unsigned n){
                            LARGE_INTEGER at{};at.QuadPart=LONGLONG(pos);DWORD got=0;S block(n,0);
                            check(SetFilePointerEx(file.h,at,nullptr,FILE_BEGIN) && ReadFile(file.h,block.data(),n,&got,nullptr) && got==n,diskError);
                            if(memcmp(block.data(),data,n))match=false;
                        },0,offset);
                        if(!match){
                            from.st.pause(Damaged,source,target,offset,incoming.size);
                            if(from.st.resume->phase!=Restart)throw Cancel{};
                            LARGE_INTEGER zero{};
                            check(SetFilePointerEx(file.h,zero,nullptr,FILE_BEGIN) && SetEndOfFile(file.h),diskError);
                            offset=0;
                        }
                        lookup(parent,target).require(nullptr);
                        from.st.progress(baseline+offset);from.st.resume->phase=Idle;
                    }
                    receive(from,source,incoming,[&](U pos,const char* data,unsigned n){
                        LARGE_INTEGER at{};at.QuadPart=LONGLONG(pos);DWORD written=0;
                        check(SetFilePointerEx(file.h,at,nullptr,FILE_BEGIN) && WriteFile(file.h,data,n,&written,nullptr) && written==n,diskError);
                        // Never skip a gap left by out-of-order READ replies.
                        if(pos==offset)offset+=n;
                        std::lock_guard<std::mutex> l(from.st.mu);from.st.bytes+=n;
                    },offset);
                    break;
                }catch(const wchar_t* e){
                    if(e!=connection || !from.st.resume || !incoming.size || from.st.stop)throw;
                    from.st.pause(Interrupted,source,target,offset,incoming.size);retry=true;
                }
            }
            // The exclusive handle identifies the exact stage, even for cleanup.
            LARGE_INTEGER actual{};
            check(GetFileSizeEx(file.h,&actual) && U(actual.QuadPart)==incoming.size,diskError);
            if(original) check(FlushFileBuffers(file.h)!=0,diskError);
            check(target.size()<32768,unsafePath);
            DWORD bytes=DWORD(target.size()*sizeof(wchar_t));
            std::vector<BYTE> buffer(sizeof(FILE_RENAME_INFO)+bytes);
            auto info=reinterpret_cast<FILE_RENAME_INFO*>(buffer.data());
            info->ReplaceIfExists=original!=nullptr; info->FileNameLength=bytes;
            memcpy(info->FileName,target.c_str(),bytes);
            if(original) {
                from.st.beforeReplace();
                lookup(parent,target).require(original);
            }
            from.st.poll();
            check(SetFileInformationByHandle(file.h,FileRenameInfo,info,DWORD(buffer.size()))!=0,diskError);
        } catch(...) {
            FILE_DISPOSITION_INFO discard{TRUE};
            SetFileInformationByHandle(file.h,FileDispositionInfo,&discard,sizeof(discard)); throw;
        }
    }
};

constexpr auto overlap=L"Пути источника и назначения пересекаются.";
struct RelaySink {
    using Order=std::less<W>;
    size_t units(const W& name) { return utf(name).size(); }
    W base;
    Sftp& to;
    bool checkAliases;
    W child(const W& parent,const W& name) { return join(parent,name); }
    bool canReplace() const { return to.replace; }
    // Unknown host aliases: test the destination namespace once for the
    // entire selection, after validating every selected kind. No payload or
    // user-chosen name is written. Only SSH_FX_NO_SUCH_FILE means absent.
    bool sharesBase(Sftp& from,size_t requiredPrefix) {
        // A deeper destination on an independent server need not exist on
        // the source. Never accept a missing selected root or a symlink.
        if(!directories(from,base,requiredPrefix)) return false;
        directories(to,base);
        W marker=join(base,tempName());
        S tmp=utf(marker),h=to.openStage(tmp);
        bool visible=false;
        Metadata initial{FILEMODE,0,0,true}; // EXCL created an empty file
        auto remove=[&]{
            // Cleanup must work on cancellation, but never through a link
            // or after an observable substitution of the empty marker.
            check(initial.mode==FILEMODE && initial.sized && !initial.size,unsafePath);
            to.verify(base,true,&marker).verifySource(initial);
            auto p=to.request(13,tmp); to.ok(p);
        };
        try {
            auto close=to.request(4,h); to.ok(close);
            initial=to.verify(base,false,&marker);
            check(initial.regular() && !initial.size,unsafePath);
            visible=from.type(marker)!=0;
        } catch(...) {
            try { remove(); } catch(...) {}
            throw;
        }
        remove(); // No result is usable if validation or cleanup fails.
        return visible;
    }
    Metadata lookup(const W& parent,const W& target) {
        directories(to,parent);
        auto existing=inspect(to,target,true);
        if(checkAliases && (existing.mode==DIR || existing.mode==FILEMODE) &&
           canonicalPath(to,target)!=target) return {LINK};
        return existing;
    }
    void put(Sftp& from,const W& source,const Metadata& incoming,const W& parent,const W& target,const Metadata* original) {
        lookup(parent,target).require(original);
        if(incoming.mode==DIR) { to.mkdir(target); check(to.type(target)==DIR,unsafePath); return; }
        to.resumable(source,parent,target,incoming.size,original!=nullptr,[&](U begin,U end,auto emit){
            receive(from,source,incoming,emit,begin,end);
        },[&](bool,U&){
            from.reconnect(true);
            directories(from,parentOf(source));
            auto now=inspect(from,source,true);
            return incoming.regular() && now.regular() && now.size==incoming.size && now.mtime==incoming.mtime;
        },[]{},[&](const W& stage){
            // v3 exposes no stable inode or compare-and-swap operation. Check
            // everything it does expose after CLOSE, just before publication.
            if(original) {
                from.st.beforeReplace();
                // A subtree may be shared even when its parent is not.
                // Check the actual closed stage through the source session
                // for equal paths only, before the final receiver checks.
                if(CompareStringOrdinal(source.c_str(),-1,target.c_str(),-1,TRUE)==CSTR_EQUAL) {
                    W dir=parentOf(source),probe=join(dir,stage.substr(stage.rfind(L'/')+1));
                    check(!from.verify(dir,false,&probe).mode,overlap);
                }
                lookup(parent,target).require(original);
            }
            // REALPATH is a separate round trip, not a validation of the
            // previous LSTAT. Keep the final destination LSTAT last.
            directories(to,parent);
            auto written=inspect(to,stage);
            check(written.mode==FILEMODE && written.sized && written.size==incoming.size,unsafePath);
            inspect(to,target,true).require(original);
        });
    }
};

// Only the target changes: children continue to read their original source paths.
template<class Sink>
W spareName(State& st,Sink& sink,const W& parent,const W& name,bool dir,std::set<W,typename Sink::Order>& reserved) {
    auto dot=dir?W::npos:name.rfind(L'.');
    if(name.find_first_not_of(L'.')>=dot) dot=W::npos;
    W stem=name.substr(0,dot),ext=dot==W::npos?L"":name.substr(dot);
    for(int i=1;i<=20000;++i) {
        st.poll();
        W suffix=L" ("+std::to_wstring(i)+L")"+ext;
        auto bytes=sink.units(suffix);
        while(!stem.empty() && sink.units(stem)+bytes>255) {
            if(IS_LOW_SURROGATE(stem.back())) stem.pop_back();
            stem.pop_back();
        }
        check(!stem.empty(),unsafePath);
        W candidate=stem+suffix;
        if(reserved.count(candidate)) continue;
        W target=sink.child(parent,candidate);
        check(target.size()<32768,unsafePath);
        if(!sink.lookup(parent,target).mode) { reserved.insert(candidate); return target; }
    }
    throw L"Нет свободного имени для копии.";
}

// Plan before publishing anything: a relay may point back into its source
// tree. Any empty alias probe is removed before enumerating children.
template<class Sink>
int copyTree(Sftp& from,Args paths,int count,Sink& sink,void* ctx,ResolveFn resolve,bool sameEndpoint,
             const int* expectedKinds) {
    struct Item {
        W source,name,target;
        size_t parent;
        Metadata incoming;
        bool merged=false;
        std::unique_ptr<Metadata> original;
    };
    std::vector<Item> items;
    auto& st=from.st; bool partial=false,prompted=false; U total=0; int files=0;
    // Breadth-first enumeration reserves all siblings before the first prompt.
    std::map<size_t,std::set<W,typename Sink::Order>> reserved;
    size_t nameBudget=64*1024*1024; // UTF-16 units, independent of file sizes
    auto add=[&](const W& path,const W& name,size_t parent,Metadata a){
        check(path.size()<32768 && items.size()<1000000 && name.size()<=nameBudget,unsafePath);
        nameBudget-=name.size();
        check(reserved[parent].insert(name).second,L"Повторяющееся имя в списке копирования.");
        if(a.mode!=FILEMODE && a.mode!=DIR) { partial=true; return; }
        // Validate the entire destination namespace before making any changes.
        W target=sink.child(parent==root?sink.base:items[parent].target,name);
        size_t cost=path.size()+name.size()+target.size();
        check(target.size()<32768 && cost<=nameBudget,unsafePath); nameBudget-=cost;
        if(a.mode==FILEMODE) check(a.sized && a.size<=LLONG_MAX);
        items.push_back({path,name,std::move(target),parent,a});
    };
    // Include a separator in each comparison; /src-old is not under /src.
    // Protect every selected branch, even if its own decision will be skip.
    std::set<W,Less> protectedNames;
    {
        std::set<W> roots;
        auto base=join(sink.base,L"");
        auto under=[](const W& path,const W& parent) {
            return path.size()>=parent.size() &&
                CompareStringOrdinal(path.data(),int(parent.size()),parent.data(),int(parent.size()),TRUE)==CSTR_EQUAL;
        };
        for(int i=0;i<count;++i) {
            check(paths && paths[i],bad); W path=absoluteRemote(paths[i]); check(path!=L"/",bad);
            W key=path+L"/";
            check(roots.insert(key).second,overlap);

            directories(from,parentOf(path));
            auto source=inspect(from,path);
            if(expectedKinds) check(source.kind()==expectedKinds[i],
                L"Тип выбранного объекта изменился. Обновите список и выберите файлы заново.");
            add(path,path.substr(path.rfind(L'/')+1),root,source);
        }
        const W* previous=nullptr;
        for(const auto& key:roots) {
            check(!previous || key.compare(0,previous->size(),*previous)!=0,overlap);
            previous=&key;
        }
        if constexpr(std::is_same_v<Sink,RelaySink>) {
            // Validate both ends of the comparison even when the SSH
            // arguments differ. Only selected roots, not every descendant.
            Sftp::Batch batch{from};
            for(size_t i=0;i<items.size();) {
                st.poll();
                while(!batch.full() && i+batch.count<items.size()) batch.append(16,items[i+batch.count].source);
                for(auto& reply:batch.exchange()) check(canonicalReply(reply)==items[i++].source,unsafePath);
            }
            check(canonicalPath(sink.to,sink.base)==sink.base,unsafePath);
            size_t ancestor=W::npos;
            for(const auto& key:roots) {
                if(under(base,key)) ancestor=key.size()-1;
                else if(under(key,base))
                    protectedNames.insert(key.substr(base.size(),key.find(L'/',base.size())-base.size()));
            }
            bool inside=ancestor!=W::npos;
            bool risk=inside || std::any_of(items.begin(),items.end(),[&](const Item& i){return protectedNames.count(i.name);});
            if(sameEndpoint || (risk && sink.sharesBase(from,ancestor))) check(!inside,overlap);
            else protectedNames.clear();
        }
        reserved[root].insert(protectedNames.begin(),protectedNames.end());
    }
    // Finish every decision before creating even the first free sibling. Children
    // of newly planned directories cannot have existing destinations.
    for(size_t i=0;i<items.size();++i) {
        st.poll(); auto& item=items[i];
        if(item.parent==root || items[item.parent].merged) {
            const W& parent=item.parent==root?sink.base:items[item.parent].target;
            auto prior=sink.lookup(parent,item.target);
            bool protectedPath=item.parent==root && protectedNames.count(item.name);
            check(!protectedPath || prior.mode,overlap);
            if(prior.mode) {
                bool merge=item.incoming.mode==DIR && prior.mode==DIR;
                bool replace=!protectedPath && item.incoming.mode==FILEMODE && prior.regular() && sink.canReplace();
                int action=merge?3:1; // remote_run: conservative legacy policy
                if(resolve) {
                    std::lock_guard<std::mutex> guard(st.callbacks);
                    st.poll();
                    prompted=true;
                    action=resolve(ctx,item.target.c_str(),item.incoming.kind(),prior.kind(),
                                   item.incoming.mode==FILEMODE?item.incoming.size:0,
                                   prior.mode==FILEMODE?prior.size:0,replace);
                    st.poll();
                }
                if(!action) throw Cancel{};
                if(action==1) { item.target.clear(); partial=true; continue; }
                if(action==2) {
                    item.target=spareName(st,sink,parent,item.name,item.incoming.mode==DIR,reserved[item.parent]);
                } else {
                    check(!protectedPath,overlap);
                    check((action==3 && merge) || (action==4 && replace),
                          L"Для этих объектов безопасная замена или объединение недоступны.");
                    item.merged=merge;
                    item.original=std::make_unique<Metadata>(prior);
                    if(merge && resolve) sink.lookup(parent,item.target).require(item.original.get());
                }
            }
        }
        if(item.incoming.mode==DIR) {
            W path=item.source; // add() may reallocate items
            directories(from,path);
            enumerateRemote(from,path,[&](const W& name,Metadata a){ add(join(path,name),name,i,a); });
        } else {
            check(item.incoming.size<=ULLONG_MAX-total); total+=item.incoming.size; ++files;
        }
    }
    // A user prompt may outlive either tree. Refresh the plan before the
    // first write, then validate each source/target at the point of use too.
    if(prompted) for(const auto& item:items) {
        if(item.target.empty()) continue;
        directories(from,parentOf(item.source));
        inspect(from,item.source).verifySource(item.incoming);
        if(item.parent==root || items[item.parent].merged) {
            auto current=sink.lookup(item.parent==root?sink.base:items[item.parent].target,item.target);
            current.require(item.original.get());
        }
    }
    { std::lock_guard<std::mutex> l(st.mu); st.total=total; st.files=files; }
    for(auto& item:items) {
        st.poll(); const W& parent=item.parent==root?sink.base:items[item.parent].target;
        if(item.target.empty() || item.merged) continue;
        { std::lock_guard<std::mutex> l(st.mu); st.name=item.name; }
        if(st.resume && item.incoming.mode==FILEMODE){
            auto after=std::find_if(items.begin()+(&item-items.data())+1,items.end(),
                [](const auto& x){return x.incoming.mode==FILEMODE && !x.target.empty();});
            st.next=after==items.end()?W{}:after->name;
        }
        sink.put(from,item.source,item.incoming,parent,item.target,item.original.get());
        if(st.resume && item.incoming.mode==FILEMODE)st.previous=item.name;
        if(item.incoming.mode==FILEMODE) { std::lock_guard<std::mutex> l(st.mu); ++st.done; }
    }
    return partial?3:0;
}
}

static int remoteImpl(Args src,int nsrc,Args env,int nenv,Args dst,int ndst,Args denv,int ndenv,
    Args paths,int count,const wchar_t* dest,void* ctx,ProgressFn progress,EntryFn entry,wchar_t* error,int cap,
    bool sameEndpoint,ResolveFn resolve,const int* expectedKinds,bool checked) {
    return monitored([&](State& st){
        check(dest && *dest && count>=0 && ndst>=0,bad);
        if(checked && count) {
            check(paths && expectedKinds,bad);
            for(int i=0;i<count;++i) check(expectedKinds[i]==0 || expectedKinds[i]==1,bad);
        }
        Sftp from(st); from.start(src,nsrc,env,nenv);
        {
            std::lock_guard<std::mutex> lock(st.mu);
            st.poll();
            check(DuplicateHandle(GetCurrentProcess(),from.process.h,GetCurrentProcess(),&st.source.h,
                                  PROCESS_TERMINATE,FALSE,0)!=0,startup);
        }
        from.init();
        if(count && !ndst) {
            LocalSink sink(dest); return copyTree(from,paths,count,sink,ctx,resolve,false,expectedKinds);
        }
        if(count) {
            Sftp to(st); to.start(dst,ndst,denv,ndenv); to.init();
            RelaySink sink{remoteFolder(to,dest),to,resolve!=nullptr};
            directories(to,sink.base);
            bool identical=nsrc==ndst && std::equal(src,src+nsrc,dst,
                [](const wchar_t* a,const wchar_t* b){ return !wcscmp(a,b); });
            return copyTree(from,paths,count,sink,ctx,resolve,sameEndpoint || identical,expectedKinds);
        }
        check(entry!=nullptr,bad);
        W path=W(dest)==L"." ? canonicalPath(from,L".") : remoteFolder(from,dest);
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

extern "C" int remote_checked(Args src,int nsrc,Args env,int nenv,Args dst,int ndst,Args denv,int ndenv,
    Args paths,int count,const wchar_t* dest,void* ctx,ProgressFn progress,EntryFn entry,wchar_t* error,int cap,
    bool sameEndpoint,ResolveFn resolve,const int* expectedKinds) {
    return remoteImpl(src,nsrc,env,nenv,dst,ndst,denv,ndenv,paths,count,dest,ctx,progress,entry,error,cap,
                      sameEndpoint,resolve,expectedKinds,true);
}

extern "C" int remote_resolve(Args src,int nsrc,Args env,int nenv,Args dst,int ndst,Args denv,int ndenv,
    Args paths,int count,const wchar_t* dest,void* ctx,ProgressFn progress,EntryFn entry,wchar_t* error,int cap,
    bool sameEndpoint,ResolveFn resolve) {
    return remoteImpl(src,nsrc,env,nenv,dst,ndst,denv,ndenv,paths,count,dest,ctx,progress,entry,error,cap,
                      sameEndpoint,resolve,nullptr,false);
}

extern "C" int remote_run(Args src,int nsrc,Args env,int nenv,Args dst,int ndst,Args denv,int ndenv,
    Args paths,int count,const wchar_t* dest,void* ctx,ProgressFn progress,EntryFn entry,wchar_t* error,int cap) {
    return remote_resolve(src,nsrc,env,nenv,dst,ndst,denv,ndenv,paths,count,dest,ctx,progress,entry,error,cap,false,nullptr);
}