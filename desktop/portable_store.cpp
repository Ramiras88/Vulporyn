#define UNICODE
#define NOMINMAX
#include "portable.h"
#include "explorer_target.h"
#include <bcrypt.h>
#include <dpapi.h>
#include <array>
#include <string_view>
#include <utility>

namespace portable {
namespace {
using std::wstring;
using std::string;
using Handle = std::unique_ptr<void, decltype(&CloseHandle)>;
constexpr size_t limit = 8388608;
constexpr auto leaf = L"\\vulporyn.vp1";
constexpr auto bad = L"Проверьте мастер-пароль и целостность копии.";
constexpr auto unavailable = L"Папка недоступна. Выберите локальную папку без ссылок.";
constexpr auto writeError = L"Копия не записана. Проверьте доступ, свободное место и содержимое папки.";

struct Password {
    // Protect the live window's password between saves; never serialize it.
    std::array<BYTE,1024> bytes{};
    DWORD size=0;
    ~Password(){ SecureZeroMemory(bytes.data(),bytes.size()); }
    bool set(const wstring& text){
        if(text.empty()) return true;
        if(text.size()>bytes.size() || text.find(L'\0')!=text.npos) return false;
        int n=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,text.data(),int(text.size()),
            reinterpret_cast<char*>(bytes.data()),int(bytes.size()),nullptr,nullptr);
        if(n<8) return false;
        size=DWORD(n);
        return CryptProtectMemory(bytes.data(),DWORD(bytes.size()),CRYPTPROTECTMEMORY_SAME_PROCESS)!=FALSE;
    }
};
struct Algorithm {
    BCRYPT_ALG_HANDLE alg=nullptr;
    ~Algorithm(){if(alg) BCryptCloseAlgorithmProvider(alg,0);}
};
struct Key {
    BCRYPT_KEY_HANDLE key=nullptr;
    BYTE derived[32]{};
    ~Key(){if(key) BCryptDestroyKey(key);SecureZeroMemory(derived,sizeof derived);}
};
PUCHAR bytes(const char* p){return reinterpret_cast<PUCHAR>(const_cast<char*>(p));}
bool digest(const string& raw,PUCHAR dst){
    Algorithm sha;
    return BCryptOpenAlgorithmProvider(&sha.alg,BCRYPT_SHA256_ALGORITHM,nullptr,0)>=0 &&
        BCryptHash(sha.alg,nullptr,0,bytes(raw.data()),ULONG(raw.size()),dst,32)>=0;
}
// Wire: VPE1 | salt16 | nonce12 | tag16 | ciphertext. Authenticate the full
// 32-byte prefix. VPP1 | SHA256 | text detects corruption, not forgery.
bool cipher(const Password& pass,PUCHAR header,PUCHAR input,ULONG count,PUCHAR output,bool encrypt){
    Algorithm sha,aes;
    Key key;
    if(BCryptOpenAlgorithmProvider(&sha.alg,BCRYPT_SHA256_ALGORITHM,nullptr,BCRYPT_ALG_HANDLE_HMAC_FLAG)<0 ||
       BCryptOpenAlgorithmProvider(&aes.alg,BCRYPT_AES_ALGORITHM,nullptr,0)<0 ||
       BCryptSetProperty(aes.alg,BCRYPT_CHAINING_MODE,(PUCHAR)BCRYPT_CHAIN_MODE_GCM,sizeof(BCRYPT_CHAIN_MODE_GCM),0)<0) return false;
    {
        Password copy=pass;
        if(!CryptUnprotectMemory(copy.bytes.data(),DWORD(copy.bytes.size()),CRYPTPROTECTMEMORY_SAME_PROCESS) ||
           BCryptDeriveKeyPBKDF2(sha.alg,copy.bytes.data(),copy.size,header+4,16,600000,key.derived,32,0)<0) return false;
    }
    if(BCryptGenerateSymmetricKey(aes.alg,&key.key,nullptr,0,key.derived,32,0)<0) return false;
    BCRYPT_AUTHENTICATED_CIPHER_MODE_INFO auth;
    BCRYPT_INIT_AUTH_MODE_INFO(auth);
    auth.pbNonce=header+20;auth.cbNonce=12;
    auth.pbAuthData=header;auth.cbAuthData=32;
    auth.pbTag=header+32;auth.cbTag=16;
    ULONG n=0;
    auto op=encrypt?BCryptEncrypt:BCryptDecrypt;
    return op(key.key,input,count,&auth,nullptr,0,output,count,&n,0)>=0 && n==count;
}
bool seal(const Password& pass,const string& data,string& blob){
    if(data.empty() || data.size()>limit || !portable_validate(data))return false;
    if(!pass.size){
        blob="VPP1";blob.resize(36);blob+=data;
        return digest(data,bytes(blob.data()+4));
    }
    blob="VPE1";blob.resize(data.size()+48);
    auto h=bytes(blob.data());
    return BCryptGenRandom(nullptr,h+4,28,BCRYPT_USE_SYSTEM_PREFERRED_RNG)>=0 &&
        cipher(pass,h,bytes(data.data()),ULONG(data.size()),h+48,true);
}
bool unseal(const Password& pass,string& blob,string& data){
    if(!pass.size){
        if(blob.compare(0,4,"VPP1") || blob.size()<=36 || blob.size()>limit+36)return false;
        data=blob.substr(36);BYTE hash[32]{};
        return digest(data,hash) && !memcmp(hash,blob.data()+4,32);
    }
    if(blob.compare(0,4,"VPE1") || blob.size()<=48 || blob.size()>limit+48)return false;
    data.resize(blob.size()-48);
    auto h=bytes(blob.data());
    if(cipher(pass,h,h+48,ULONG(data.size()),bytes(data.data()),false))return true;
    SecureZeroMemory(data.data(),data.size());return false;
}
struct Identity {
    DWORD volume,hi,lo;
    bool operator==(const Identity& o)const{return volume==o.volume && hi==o.hi && lo==o.lo;}
};
using Chain=std::vector<Identity>;
struct Folder {
    Chain ids;
    std::vector<Handle> pins;
    bool lock(const wstring& dir,bool make){
        using namespace explorer_target::detail;
        if(dir.size()<=3 || dir.size()+46>=MAX_PATH || !ordinary(dir))return false;
        wchar_t mapping[1024]{};
        if(!QueryDosDeviceW(dir.substr(0,2).c_str(),mapping,1024) ||
           !local_drive(GetDriveTypeW(dir.substr(0,3).c_str()),mapping))return false;
        for(size_t pos=3;;){
            auto part=dir.substr(0,pos);
            if(make && part==dir && !CreateDirectoryW(part.c_str(),nullptr) && GetLastError()!=ERROR_ALREADY_EXISTS)return false;
            HANDLE h=CreateFileW(part.c_str(),FILE_LIST_DIRECTORY|FILE_READ_ATTRIBUTES,FILE_SHARE_READ|FILE_SHARE_WRITE,
                nullptr,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS,nullptr);
            if(h==INVALID_HANDLE_VALUE)return false;
            pins.emplace_back(h,CloseHandle);
            BY_HANDLE_FILE_INFORMATION info{};
            if(GetFileType(h)!=FILE_TYPE_DISK || !GetFileInformationByHandle(h,&info) || !directory(info.dwFileAttributes) ||
               (!ids.empty() && (ids.front().volume!=info.dwVolumeSerialNumber || !(info.nFileIndexHigh|info.nFileIndexLow))))return false;
            ids.push_back({info.dwVolumeSerialNumber,info.nFileIndexHigh,info.nFileIndexLow});
            if(part==dir)return true;
            pos=dir.find(L'\\',pos+1);
        }
    }
};
struct Window {
    wstring dir;
    Chain ids;
    string data,original;
    Password pass;
    ~Window(){SecureZeroMemory(data.data(),data.size());SecureZeroMemory(original.data(),original.size());}
};
std::unique_ptr<Window> current;
bool emptyDir(const wstring& dir){
    WIN32_FIND_DATAW entry{};
    HANDLE h=FindFirstFileW((dir+L"\\*").c_str(),&entry);
    if(h==INVALID_HANDLE_VALUE)return GetLastError()==ERROR_FILE_NOT_FOUND;
    bool empty=true;
    do{
        if(wcscmp(entry.cFileName,L".") && wcscmp(entry.cFileName,L"..")){empty=false;break;}
    }while(FindNextFileW(h,&entry));
    bool ok=empty && GetLastError()==ERROR_NO_MORE_FILES;
    FindClose(h);return ok;
}
bool readBlob(const wstring& path,string& blob){
    HANDLE h=CreateFileW(path.c_str(),GENERIC_READ,FILE_SHARE_READ,nullptr,OPEN_EXISTING,
        FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_OPEN_NO_RECALL,nullptr);
    if(h==INVALID_HANDLE_VALUE)return false;
    Handle close(h,CloseHandle);BY_HANDLE_FILE_INFORMATION info{};
    if(GetFileType(h)!=FILE_TYPE_DISK || !GetFileInformationByHandle(h,&info) || info.nNumberOfLinks!=1 ||
       (info.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT|FILE_ATTRIBUTE_DEVICE|
         FILE_ATTRIBUTE_OFFLINE|FILE_ATTRIBUTE_RECALL_ON_OPEN|FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS)) ||
       info.nFileSizeHigh || info.nFileSizeLow>limit+48 || info.nFileSizeLow<=36)return false;
    blob.resize(info.nFileSizeLow);DWORD n=0;
    return ReadFile(h,blob.data(),info.nFileSizeLow,&n,nullptr) && n==info.nFileSizeLow;
}
// Serialize cooperating writers. The exclusive, randomly named stage is renamed
// by handle, never by reopening a pathname. Check the original under the lock.
bool publish(const wstring& dir,const string& raw,const string* expected){
    const wstring dest=dir+leaf;
    if(!expected && !emptyDir(dir))return false;
    HANDLE lock=CreateFileW((dir+L"\\.vulporyn-write").c_str(),GENERIC_WRITE|DELETE,0,nullptr,CREATE_NEW,
        FILE_FLAG_DELETE_ON_CLOSE|FILE_FLAG_OPEN_REPARSE_POINT,nullptr);
    if(lock==INVALID_HANDLE_VALUE)return false;
    Handle guard(lock,CloseHandle);
    BYTE random[12];if(BCryptGenRandom(nullptr,random,sizeof random,BCRYPT_USE_SYSTEM_PREFERRED_RNG)<0)return false;
    wstring tmp=dir+L"\\.vp-";
    for(auto byte:random){constexpr auto hex=L"0123456789abcdef";tmp+=hex[byte>>4];tmp+=hex[byte&15];}
    auto length=DWORD(dest.size()*sizeof(wchar_t));
    std::vector<BYTE> storage(sizeof(FILE_RENAME_INFO)+length,0);
    auto rename=reinterpret_cast<FILE_RENAME_INFO*>(storage.data());
    rename->ReplaceIfExists=expected!=nullptr;rename->FileNameLength=length;
    memcpy(rename->FileName,dest.data(),length);
    string before;
    if(expected)before.reserve(limit+48);
    HANDLE h=CreateFileW(tmp.c_str(),GENERIC_WRITE|DELETE,0,nullptr,CREATE_NEW,FILE_FLAG_WRITE_THROUGH,nullptr);
    if(h==INVALID_HANDLE_VALUE)return false;
    Handle close(h,CloseHandle);DWORD written=0;
    bool ok=WriteFile(h,raw.data(),DWORD(raw.size()),&written,nullptr) && written==raw.size() && FlushFileBuffers(h) &&
        (!expected || (readBlob(dest,before) && before==*expected)) &&
        SetFileInformationByHandle(h,FileRenameInfo,rename,DWORD(storage.size()));
    if(!ok){FILE_DISPOSITION_INFO drop{TRUE};SetFileInformationByHandle(h,FileDispositionInfo,&drop,sizeof(drop));}
    return ok;
}
} // namespace
bool active() noexcept{return bool(current);}
const string& payload() noexcept{static const string empty;return current?current->data:empty;}
bool create(const wstring& dir,const string& data,const wstring& password,wstring& error) try {
    error=L"Проверьте настройки и длину мастер-пароля (8–1024 байта UTF-8).";
    Password pass;string blob;
    if(active() || !pass.set(password) || !seal(pass,data,blob))return false;
    Folder folder;error=unavailable;
    if(!folder.lock(dir,true))return false;
    error=L"Папка не пуста. Выберите новую или пустую папку.";
    if(!emptyDir(dir))return false;
    error=writeError;
    if(!publish(dir,blob,nullptr))return false;
    error.clear();return true;
}catch(...){return false;}
bool attach(const wstring& dir,const wstring& password,wstring& error) try {
    error=unavailable;
    if(active())return false;
    auto w=std::make_unique<Window>();w->dir=dir;
    Folder folder;
    if(!folder.lock(dir,false) || !readBlob(dir+leaf,w->original))return false;
    w->ids=std::move(folder.ids);
    error=bad;
    if(!w->pass.set(password) || !unseal(w->pass,w->original,w->data))return false;
    error=L"Повреждены данные или эта версия копии не поддерживается.";
    if(!portable_validate(w->data))return false;
    current=std::move(w);error.clear();return true;
}catch(...){return false;}
bool persist(const string& data) try {
    if(!active())return false;
    auto& w=*current;
    string raw;
    if(!seal(w.pass,data,raw))return false;
    string next=data;Folder folder;
    if(!folder.lock(w.dir,false) || folder.ids!=w.ids || !publish(w.dir,raw,&w.original))return false;
    w.original.swap(raw);w.data.swap(next);return true;
}catch(...){return false;}
bool spawn(HWND){
    wchar_t exe[32768]{};
    DWORD n=GetModuleFileNameW(nullptr,exe,DWORD(std::size(exe)));
    if(!n || n>=std::size(exe))return false;
    wstring line=L"\""+wstring(exe)+L"\" --portable-open";
    STARTUPINFOW si{};si.cb=sizeof si;PROCESS_INFORMATION pi{};
    if(!CreateProcessW(exe,line.data(),nullptr,nullptr,FALSE,0,nullptr,nullptr,&si,&pi))return false;
    CloseHandle(pi.hThread);CloseHandle(pi.hProcess);return true;
}
} // namespace portable
