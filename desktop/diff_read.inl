// Included in files_ui.cpp. No shell, upload ticket, draft, or local staging.
namespace filediff {
bool route(const Server& s){
    if(!s || !s->target.guard || !s->live() || s->locked())return false;
    const auto& original=s->target;
    FilesTarget now;
    if(!files_resolve(original.tab,now) || !now.guard)return false;
    DWORD pid=GetProcessId(now.guard);
    CloseHandle(now.guard);
    return pid && pid==GetProcessId(original.guard) && s->live() &&
        now.label==original.label && now.args==original.args &&
        std::is_permutation(now.env.begin(),now.env.end(),original.env.begin(),original.env.end());
}
struct ReadPair {
    Server left,right; // nullptr on the right means an explicitly selected local file
    Str first,second,problem;
    vpdiff::Model model;
    std::atomic<bool> stop{false},done{false};
    std::string bytesIn;
    bool received=false;
    static bool cancelled(void* ctx) noexcept {
        auto& self=*static_cast<ReadPair*>(ctx);
        return self.stop || !self.left->live() || (self.right && !self.right->live());
    }
    static void receive(void* ctx,const char* data,int n) noexcept {
        auto& self=*static_cast<ReadPair*>(ctx);
        if(n<0 || size_t(n)>edittext::limit || (n && !data))return;
        try{self.bytesIn.assign(data?data:"",n);self.received=true;}catch(...){}
    }
    bool remote(const Server& s,const Str& path,std::string& out){
        if(cancelled(this))return false;
        auto args=argvOf(s->target.args),env=argvOf(s->target.env);
        wchar_t error[1024]{};received=false;
        // edit_run mode zero performs only the bounded, checked SFTP OPEN/READ.
        if(args.empty() || edit_run(args.data(),int(args.size()),env.data(),int(env.size()),
            s->target.guard,path.c_str(),0,nullptr,0,nullptr,0,this,cancelled,receive,error,1024) || !received){
            problem=L"Не удалось прочитать файл по SFTP. Проверьте путь, права и размер (до 1 МиБ).";
            return false;
        }
        out=std::move(bytesIn);return true;
    }
    bool local(std::string& out){
        using namespace explorer_target::detail;
        problem=L"Нужен обычный локальный файл до 1 МиБ, без ссылок и сетевых путей.";
        if(cancelled(this) || !ordinary(second) || second.size()<=3)return false;
        explorer_target::Target folder;
        folder.path=second.substr(0,std::max<size_t>(3,second.rfind(L'\\')));
        DirectoryPins pins;
        if(!identify(folder,&pins) || cancelled(this))return false;
        auto file=CreateFileW(second.c_str(),GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,
                              FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_OPEN_NO_RECALL,nullptr);
        if(file==INVALID_HANDLE_VALUE)return false;
        std::unique_ptr<void,decltype(&CloseHandle)> pin(file,CloseHandle);
        BY_HANDLE_FILE_INFORMATION info{};
        if(GetFileType(file)!=FILE_TYPE_DISK || !GetFileInformationByHandle(file,&info) ||
           (info.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT|FILE_ATTRIBUTE_DEVICE|
                FILE_ATTRIBUTE_OFFLINE|FILE_ATTRIBUTE_RECALL_ON_OPEN|FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)) ||
           info.nFileSizeHigh || info.nFileSizeLow>edittext::limit)return false;
        out.resize(size_t(info.nFileSizeLow)+1);
        DWORD n=0;
        if(!ReadFile(file,out.data(),DWORD(out.size()),&n,nullptr) || n!=info.nFileSizeLow)return false;
        out.resize(n);problem.clear();return true;
    }
    void run() noexcept {
        try{
            std::string a,b;
            if((right || local(b)) && remote(left,first,a) && (!right || remote(right,second,b)) && !cancelled(this))
                model=vpdiff::compare(a,b);
            else if(problem.empty())problem=L"Чтение отменено.";
        }catch(...){problem=L"Не удалось сравнить файлы.";}
        done=true;
    }
};
}
