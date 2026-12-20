#pragma once
// Included next to the manager's Profile and Store. Import never opens SSH.
namespace ssh_import {
enum Format : unsigned { OpenSSH, Csv, Putty, Moba, Tabby };
constexpr LPCWSTR formats[]={L"OpenSSH",L"CSV",L"PuTTY",L"MobaXterm",L"Tabby"};
constexpr bool fileGroups(unsigned format){return format==Csv || format==Moba || format==Tabby;}
struct Row {
    Str name, address, reason;
    bool allowed=false, checked=false, manual=false;
    Str group;
    unsigned format=OpenSSH;
    bool duplicate=false;
};
using Rows = std::vector<Row>;
struct Saved {
    const wchar_t* name;
    size_t nameLen;
    const wchar_t* address;
    size_t addressLen;
};
using Emit = bool (*)(void*,const wchar_t*,const wchar_t*,unsigned,const wchar_t*,unsigned);
extern "C" unsigned vp_ssh_import(const char*,size_t,const Saved*,size_t,void*,Emit);

bool collect(void* context,LPCWSTR name,LPCWSTR address,unsigned status,LPCWSTR group,unsigned format) noexcept {
    try {
        auto& rows=*static_cast<Rows*>(context);
        if(format>=std::size(formats) || rows.size()>=4096 ||
           (!rows.empty() && rows.front().format!=format)) return false;
        Row r{name,address,{}};
        r.group=group;r.format=format;
        switch(status){
        case 0: r.allowed=r.checked=true; break;
        case 1: r.reason=L"Проверьте имя, группу, логин, адрес и порт (1–65535)."; break;
        case 2: r.reason=L"Не указан логин. Добавьте пользователя в файл."; break;
        case 3: r.reason=L"Есть неподдерживаемые параметры подключения"; break;
        case 4: r.duplicate=true; r.reason=L"Уже есть профиль с таким именем или адресом"; break;
        case 5: r.allowed=r.manual=true; r.reason=L"Только адрес. Задайте SSH-ключ вручную перед подключением"; break;
        case 6: r.reason=L"Нужен прокси или шлюз. Прямое подключение не создаётся."; break;
        case 7: r.reason=L"Неподдерживаемый протокол. Добавляются только профили SSH."; break;
        default: return false;
        }
        rows.push_back(std::move(r));
        return true;
    } catch(...) {return false;}
}

// A single explicitly chosen local file. No UNC, device paths, alternate streams,
// directory junctions, symbolic links or cloud recall on opening this source.
bool localPath(const Str& path){
    if(path.size()<4 || path[1]!=L':' || path[2]!=L'\\' || path.find(L':',2)!=Str::npos ||
       path.find_first_of(L"/\r\n\0",0,4)!=Str::npos ||
       !((path[0]>=L'A' && path[0]<=L'Z') || (path[0]>=L'a' && path[0]<=L'z'))) return false;
    UINT kind=GetDriveTypeW(path.substr(0,3).c_str());
    if(kind!=DRIVE_FIXED && kind!=DRIVE_REMOVABLE && kind!=DRIVE_RAMDISK) return false;
    for(size_t start=3;;){
        size_t end=path.find(L'\\',start);
        auto part=path.substr(start,end-start);
        if(part.empty() || part.back()==L'.' || part.back()==L' ') return false;
        DWORD attrs=GetFileAttributesW(path.substr(0,end).c_str());
        if(attrs==INVALID_FILE_ATTRIBUTES || (attrs&(FILE_ATTRIBUTE_REPARSE_POINT|FILE_ATTRIBUTE_OFFLINE))) return false;
        if(end==Str::npos) return !(attrs&FILE_ATTRIBUTE_DIRECTORY);
        if(!(attrs&FILE_ATTRIBUTE_DIRECTORY)) return false;
        start=end+1;
    }
}

bool preview(const Str& path,const Profiles& existing,Rows& rows,Str& error){
    rows.clear();
    error=L"Выберите локальный файл профилей SSH без ссылок.";
    if(!localPath(path)) return false;
    HANDLE f=CreateFileW(path.c_str(),GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,
                         FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_SEQUENTIAL_SCAN,nullptr);
    if(f==INVALID_HANDLE_VALUE) return false;
    BY_HANDLE_FILE_INFORMATION info{};
    bool ok=GetFileType(f)==FILE_TYPE_DISK && GetFileInformationByHandle(f,&info) &&
        !(info.dwFileAttributes&(FILE_ATTRIBUTE_REPARSE_POINT|FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_OFFLINE));
    if(!ok || info.nFileSizeHigh || info.nFileSizeLow>1024*1024 || !info.nFileSizeLow){
        CloseHandle(f);
        if(ok) error=L"Нужен непустой файл до 1 МиБ.";
        return false;
    }
    std::string source(info.nFileSizeLow,'\0');
    DWORD n=0;
    ok=ReadFile(f,source.data(),info.nFileSizeLow,&n,nullptr) && n==info.nFileSizeLow;
    CloseHandle(f);
    if(!ok){error=L"Не удалось прочитать файл"; return false;}
    std::vector<Saved> saved;
    for(const auto& p:existing) saved.push_back({p.name.c_str(),p.name.size(),p.address.c_str(),p.address.size()});
    auto result=vp_ssh_import(source.data(),source.size(),saved.data(),saved.size(),&rows,collect);
    SecureZeroMemory(source.data(),source.size());
    switch(result){
    case 0: error.clear(); return !rows.empty();
    case 2: error=L"Include и Match не поддерживаются. Выберите отдельный файл с простыми блоками Host"; break;
    case 3: error=L"Слишком сложная конфигурация. Выберите меньший файл"; break;
    case 4: error=L"Нет отдельных профилей для импорта. Маски Host не создают профили."; break;
    case 5: error=L"Не удалось распознать формат или структуру файла SSH."; break;
    case 6: error=L"Файл Tabby зашифрован. Выберите незашифрованный файл."; break;
    case 7: error=L"Проверьте строки CSV и заголовки: name,host,user,port,group."; break;
    default: error=L"Проверьте синтаксис и кодировку UTF-8 (для PuTTY также UTF-16LE с BOM).";
    }
    rows.clear(); return false;
}

// Match the source parser for typed overrides, including invisible separators.
constexpr bool blocked(wchar_t c){
    return c<32 || (c>=127 && c<=159) || c==0x061c || (c>=0x200b && c<=0x200f) ||
           (c>=0x2028 && c<=0x202e) || (c>=0x2060 && c<=0x206f) || c==0xfeff;
}
bool metadata(const Str& s,size_t maximum){
    if(s.empty()) return true;
    auto space=[](wchar_t c){return c==L' ' || c==0xa0 || c==0x1680 || (c>=0x2000 && c<=0x200a) ||
                                   c==0x202f || c==0x205f || c==0x3000;};
    if(s.size()>maximum || space(s.front()) || space(s.back())) return false;
    if(std::any_of(s.begin(),s.end(),blocked)) return false;
    return WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,s.data(),int(s.size()),nullptr,0,nullptr,nullptr)>0;
}

// nullopt keeps each file group; an explicit empty string removes grouping.
bool commit(Store& db,const Rows& rows,const std::optional<Str>& destination,Str& error){
    Profiles next=db.items;
    error=L"Проверьте выбранные профили";
    for(const auto& r:rows) if(r.checked){
        if(!r.allowed || r.name.empty() || !metadata(r.name,96) || !ssh_valid(r.address.c_str(),0,L"")) return false;
        const auto& group=destination?*destination:r.group;
        if(!metadata(group,64)){error=L"Проверьте группу: до 64 знаков, без пробелов по краям.";return false;}
        next.push_back(Profile{r.name,r.address,group,{}});
    }
    if(next.size()==db.items.size()) return false;
    if(next.size()>4096){error=L"В менеджере может быть не более 4096 профилей"; return false;}
    // Store compares the complete snapshot under the same writer lock as manual edits.
    if(!db.commit(std::move(next),db.preferred)){
        error=L"Не сохранено. Откройте менеджер заново и проверьте доступ к файлу";
        return false;
    }
    error.clear(); return true;
}
} // namespace ssh_import
