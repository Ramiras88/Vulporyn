// Included after remote_engine.inl. Text encoding and line endings belong to
// the caller. No local files, remote shell, truncate or overwriting rename.
namespace {
constexpr int editLimit=1024*1024;
constexpr auto editBad=L"Некорректные параметры редактора SFTP.";
constexpr auto editLarge=L"Редактор поддерживает файлы до 1 МиБ.";
constexpr auto editRights=L"Нельзя безопасно сохранить права и владельца файла на этом сервере.";

struct EditWatch {
    HANDLE guard;
    void* context;
    bool (*cancelled)(void*);
    std::atomic<bool> staging{false},interrupted{false};
    U deadline=0; // caller thread only
    bool live() const { return guard && guard!=INVALID_HANDLE_VALUE && WaitForSingleObject(guard,0)==WAIT_TIMEOUT; }
    void poll() const { if(interrupted || !live()) throw Cancel{}; }
    static bool tick(void* ctx,U,U,int,int,const wchar_t*) {
        auto& self=*static_cast<EditWatch*>(ctx);
        if(!self.interrupted && self.live() && !(self.cancelled && self.cancelled(self.context))) return true;
        self.interrupted=true;
        // Keep the channel available for bounded rollback/cleanup. Do not
        // turn an acknowledged publication into a cancellation afterwards.
        if(!self.deadline) self.deadline=GetTickCount64()+5000;
        return self.staging && GetTickCount64()<self.deadline;
    }
};

struct EditFile {
    Sftp& ftp;
    EditWatch& watch;
    W base,dir;
    S& bytes;
    W& recovery;
    W folder,stage,backup;
    Metadata container,created;
    size_t written=0;
    bool madeFolder=false,madeStage=false,moved=false,publishing=false,published=false;

    static bool owner(const Metadata& a,const Metadata& b) {
        return a.owner && b.owner && a.uid==b.uid && a.gid==b.gid;
    }
    static void same(const Metadata& a,const Metadata& b) {
        a.verifySource(b);
        check(a.access==b.access && a.owner==b.owner && (!a.owner || owner(a,b)),unsafePath);
    }
    void parent() {
        directories(ftp,dir);
        check(canonicalPath(ftp,dir)==dir && ftp.type(dir)==DIR,unsafePath);
    }
    Metadata folderInfo() {
        parent();
        check(ftp.type(folder)==DIR && canonicalPath(ftp,folder)==folder,unsafePath);
        auto a=inspect(ftp,folder);
        check(a.mode==DIR && a.owner,unsafePath);
        return a;
    }
    void privateFolder() {
        auto a=folderInfo();
        // A setgid parent may propagate its group to new directories.
        check(owner(a,container) && a.access==container.access && (a.access&~02000u)==0700,editRights);
    }
    Metadata ordinary(const W& path) {
        if(path==stage) privateFolder(); else parent();
        check(ftp.type(path)==FILEMODE && canonicalPath(ftp,path)==path,unsafePath);
        auto a=inspect(ftp,path);
        check(a.mode==FILEMODE && a.sized,unsafePath);
        check(a.size<=editLimit,editLarge);
        return a;
    }
    Metadata handleInfo(const S& h) {
        auto q=ftp.request(8,h); auto r=ftp.reply(q);
        return Sftp::statOf(r,false);
    }
    void close(const S& h) { auto q=ftp.request(4,h); ftp.ok(q); }
    Metadata load(const W& path,S& out,bool cleanup=false) {
        auto a=ordinary(path);
        out.clear(); out.reserve(size_t(a.size));
        auto open=ftp.request(3,utf(path));
        auto h=getHandle(ftp.reply(open.num(1).num(0)));
        try {
            same(handleInfo(h),a);
            // One outstanding request: even on a failed READ the next reply
            // belongs to CLOSE, so the channel is still usable for rollback.
            for(;;) {
                if(!cleanup) watch.poll();
                unsigned want=unsigned(std::min<U>(32768,a.size-out.size()+1));
                auto q=ftp.request(5,h);
                auto r=ftp.reply(q.num(0).num(unsigned(out.size())).num(want));
                if(r.s[0]==STATUS) { check(r.number()==1 && out.size()==a.size,remote); break; }
                check(r.s[0]==103,remote);
                auto block=r.text();
                check(!block.empty() && block.size()<=want && r.pos==r.s.size());
                check(out.size()+block.size()<=a.size,unsafePath);
                out+=block;
            }
            same(handleInfo(h),a);
        } catch(...) { try { close(h); } catch(...) {} throw; }
        close(h);
        // Avoid another REALPATH round trip between a byte comparison and
        // a move/remove. Finish with LSTAT, including the parent chain.
        if(path==stage) privateFolder(); else directories(ftp,dir);
        same(inspect(ftp,path),a);
        return a;
    }
    void prepare(const S& draft,const Metadata* prior) {
        folder=join(dir,tempName()+L".d");
        stage=join(folder,tempName());
        backup=join(dir,tempName()+L".bak");
        parent(); watch.poll();
        ftp.mkdir(folder); madeFolder=true;
        container=folderInfo(); privateFolder(); watch.poll();
        auto h=ftp.openStage(utf(stage)); madeStage=true;
        try {
            created=handleInfo(h);
            check(created.mode==FILEMODE && created.sized && !created.size && created.access==0600 &&
                  owner(created,container) && (!prior || owner(created,*prior)),editRights);
            same(ordinary(stage),created);
            while(written<draft.size()) {
                watch.poll();
                auto data=draft.substr(written,32768);
                auto q=ftp.request(6,h);
                ftp.ok(q.num(0).num(unsigned(written)).str(data));
                written+=data.size();
            }
            // Restore ordinary bits only on our EXCL handle, still below
            // the 0700 directory. Never chmod a path or change uid/gid.
            auto a=handleInfo(h);
            check(a.mode==FILEMODE && a.sized && a.size==written && owner(a,created) && a.access==0600,editRights);
            if(prior && prior->access!=0600) {
                privateFolder(); watch.poll();
                auto q=ftp.request(10,h); ftp.ok(q.num(4).num(prior->access));
                created.access=prior->access;
                a=handleInfo(h);
                check(owner(a,created) && a.access==created.access,editRights);
            }
        } catch(...) { try { close(h); } catch(...) {} throw; }
        close(h);
    }
    Metadata verifyStage(const W& path,const S& draft,bool cleanup=false) {
        S stored;
        auto a=load(path,stored,cleanup);
        check(owner(a,created) && a.access==created.access && stored.size()==written &&
              draft.compare(0,written,stored)==0,unsafePath);
        return a;
    }
    void removeFile(const W& path) { auto q=ftp.request(13,utf(path)); ftp.ok(q); }
    void cleanup(const S& draft) {
        check(!publishing,connection);
        if(madeStage) {
            verifyStage(stage,draft,true);
            removeFile(stage); madeStage=false;
        }
        if(madeFolder) {
            auto a=folderInfo();
            check(owner(a,container) && a.access==container.access,unsafePath);
            auto q=ftp.request(15,utf(folder)); ftp.ok(q); madeFolder=false;
        }
    }
    // SSH_FXP_RENAME (v3), never posix-rename. An unanswered request is
    // ambiguous: don't replay it or delete either potentially moved name.
    bool move(const W& src,const W& dst) {
        auto q=ftp.request(18,utf(src)); auto r=ftp.reply(q.str(utf(dst)));
        check(r.s[0]==STATUS); return r.number()==0;
    }
    void restore() {
        // Restore the *actual* moved file, even if a concurrent edit made it
        // different from the requested base. Never displace a new arrival.
        parent();
        check(!ftp.type(base) && ftp.type(backup)==FILEMODE && canonicalPath(ftp,backup)==backup &&
              ftp.type(backup)==FILEMODE && move(backup,base),unsafePath);
        moved=false; recovery.clear();
    }
    int publish(const Metadata& prior,const S& original,const S& draft,bool mine) {
        auto ready=verifyStage(stage,draft);
        ftp.st.beforeReplace(); watch.poll();
        W target=mine ? base+L".mine" : base;
        if(!mine) {
            auto latest=load(base,bytes);
            if(bytes!=original) return 3;
            same(latest,prior);
            recovery=backup;
            if(!watch.live() || watch.interrupted) { recovery.clear(); throw Cancel{}; }
            if(!move(base,backup)) { recovery.clear(); throw remote; }
            moved=true;
            auto actual=load(backup,bytes);
            if(bytes!=original) { restore(); return 3; }
            same(actual,prior);
        }
        ftp.st.beforeReplace();
        if(mine) ordinary(base);
        check(!ftp.type(target),unsafePath);
        // The absence check itself is a remote round trip. Check our private
        // file last; v3 RENAME must still reject a late destination.
        same(verifyStage(stage,draft),ready);
        watch.poll();
        publishing=true;
        bool ok=move(stage,target);
        publishing=false;
        check(ok,remote);
        published=true; madeStage=false;
        same(verifyStage(target,draft,true),ready);
        if(moved) {
            // A writer may have retained an open handle across both renames.
            // Re-read before REMOVE; keep and identify a changed backup.
            auto finalBase=load(backup,bytes,true);
            check(bytes==original,unsafePath); same(finalBase,prior);
            removeFile(backup);
            moved=false; recovery.clear();
        }
        return 0;
    }
    int run(int mode,const S& original,const S& draft) {
        bool mine=mode==2;
        auto prior=mine ? ordinary(base) : load(base,bytes);
        if(!mode) return 0;
        if(mine) check(!ftp.type(base+L".mine"),L"Файл .mine уже существует.");
        else {
            if(bytes!=original) return 3;
            check(prior.owner && (prior.access&0600)==0600 && !(prior.access&07000),editRights);
        }
        watch.staging=true;
        ftp.st.beforeReplace(); watch.poll();
        int result;
        try {
            prepare(draft,mine ? nullptr : &prior);
            result=publish(prior,original,draft,mine);
        } catch(...) {
            if(moved && !published) { try { restore(); } catch(...) {} }
            try { cleanup(draft); } catch(...) { if(recovery.empty()) recovery=folder; }
            throw;
        }
        try { cleanup(draft); } catch(...) { recovery=folder; throw; }
        return result;
    }
};
}

extern "C" int edit_run(const wchar_t* const* args,int argc,const wchar_t* const* env,int envc,
    HANDLE guard,const wchar_t* path,int mode,const char* original,int originalLen,const char* draft,int draftLen,
    void* context,bool (*cancelled)(void*),void (*receive)(void*,const char*,int),wchar_t* error,int cap) {
    EditWatch watch{guard,context,cancelled};
    S bytes;
    W recovery;
    int code=monitored([&](State& st){
        check(path && *path && (receive || mode==2) && mode>=0 && mode<=2 && originalLen>=0 && draftLen>=0 &&
              (!originalLen || original) && (!draftLen || draft),editBad);
        check(originalLen<=editLimit && draftLen<=editLimit,editLarge);
        W base=absoluteRemote(path);
        check(base!=L"/" && base==path,unsafePath);
        Sftp ftp(st);
        ftp.start(args,argc,env,envc); ftp.init();
        EditFile edit{ftp,watch,base,parentOf(base),bytes,recovery};
        return edit.run(mode,S(original ? original : "",originalLen),S(draft ? draft : "",draftLen));
    },&watch,EditWatch::tick,nullptr,error,cap);
    if(!recovery.empty()) {
        if(error && cap>0) _snwprintf_s(error,size_t(cap),_TRUNCATE,
            L"Проверьте сохранение и резервный путь на сервере: %ls",recovery.c_str());
        return 2;
    }
    if(code==3 || (!code && mode==0)) {
        if(error && cap>0) *error=0;
        if(watch.interrupted || !watch.live()) return 1;
        receive(context,bytes.data(),int(bytes.size()));
    }
    return code;
}
