#pragma once
// Explorer drop destination. Only candidate() is suitable for mouse movement.
#include <windows.h>
#include <exdisp.h>
#include <shlobj.h>
#include <shlguid.h>
#include <uiautomationclient.h>
#include <wrl/client.h>
#include <cstring>
#include <memory>
#include <string>
#include <string_view>
#include <vector>

namespace explorer_target {
struct Target {
    HWND root{}, view{};
    DWORD pid{};
    std::wstring path;
    HWND surface{}; // actual list HWND inside SHELLDLL_DefView
    std::vector<FILE_ID_INFO> ids; // volume + file ID, drive root through leaf
};

namespace detail {
inline wchar_t upper(wchar_t c){
    return c>=L'a' && c<=L'z' ? wchar_t(c-L'a'+L'A') : c;
}

// Reject Win32 aliases before doing any I/O. Never normalize a displayed path
// into a different destination, including DOS devices with extensions or ADS.
inline bool ordinary(std::wstring_view path){
    using View=std::wstring_view;
    if(path.size()<3 || path.size()>=MAX_PATH || upper(path[0])<L'A' || upper(path[0])>L'Z' ||
       path[1]!=L':' || path[2]!=L'\\') return false;
    path.remove_prefix(3);
    if(path.empty()) return true; // drive root
    for(;;){
        auto end=path.find(L'\\');
        auto part=path.substr(0,end);
        if(part.empty() || part.size()>255 || part.back()==L'.' || part.back()==L' ' ||
           part.find_first_of(L"/<>:\"|?*")!=View::npos) return false;
        for(auto c:part)
            if(c<L' ' || (c>=0x202a && c<=0x202e) || (c>=0x2066 && c<=0x2069)) return false;
        std::wstring stem(part.substr(0,part.find(L'.')));
        while(!stem.empty() && stem.back()==L' ') stem.pop_back();
        for(auto& c:stem) c=upper(c);
        if(stem==L"NUL" || stem==L"CON" || stem==L"AUX" || stem==L"PRN" ||
           stem==L"CONIN$" || stem==L"CONOUT$" || stem==L"CLOCK$") return false;
        if(stem.size()==4 && (stem.compare(0,3,L"COM")==0 || stem.compare(0,3,L"LPT")==0) &&
           View(L"0123456789¹²³").find(stem[3])!=View::npos) return false;
        if(end==View::npos) return true;
        path.remove_prefix(end+1);
    }
}

inline bool local_drive(UINT kind,std::wstring_view mapping){
    // In particular, a SUBST drive may conceal a junction above its root.
    constexpr std::wstring_view prefix=LR"(\Device\HarddiskVolume)";
    return (kind==DRIVE_FIXED || kind==DRIVE_REMOVABLE) && mapping.size()>prefix.size() &&
           mapping.substr(0,prefix.size())==prefix &&
           mapping.find_first_not_of(L"0123456789",prefix.size())==std::wstring_view::npos;
}
inline bool directory(DWORD attrs){
    return (attrs&FILE_ATTRIBUTE_DIRECTORY) && !(attrs&(FILE_ATTRIBUTE_REPARSE_POINT|
        FILE_ATTRIBUTE_DEVICE|FILE_ATTRIBUTE_OFFLINE|FILE_ATTRIBUTE_RECALL_ON_OPEN|FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS));
}
inline bool same_ids(const Target& a,const Target& b){
    if(a.path!=b.path || a.ids.empty() || a.ids.size()!=b.ids.size()) return false;
    for(size_t i=0;i<a.ids.size();++i){
        if(a.ids[i].VolumeSerialNumber!=b.ids[i].VolumeSerialNumber ||
           std::memcmp(&a.ids[i].FileId,&b.ids[i].FileId,sizeof(FILE_ID_128))) return false;
    }
    return true;
}

// Pin each parent against rename while opening the next component. Do not
// leave locks on the user's folders during a prompt or a queued download.
using DirectoryPins=std::vector<std::unique_ptr<void,decltype(&CloseHandle)>>;
inline bool identify(Target& target,DirectoryPins* keep=nullptr){
    target.ids.clear();
    const auto& path=target.path;
    if(!ordinary(path)) return false;
    wchar_t mapping[1024]{};
    if(!QueryDosDeviceW(path.substr(0,2).c_str(),mapping,1024) ||
       !local_drive(GetDriveTypeW(path.substr(0,3).c_str()),mapping)) return false;
    using Handle=std::unique_ptr<void,decltype(&CloseHandle)>;
    std::vector<Handle> parents;
    std::vector<FILE_ID_INFO> ids;
    for(size_t end=3;;){
        HANDLE file=CreateFileW(path.substr(0,end).c_str(),FILE_READ_ATTRIBUTES,
            FILE_SHARE_READ|FILE_SHARE_WRITE,nullptr,OPEN_EXISTING,
            FILE_FLAG_OPEN_REPARSE_POINT|FILE_FLAG_BACKUP_SEMANTICS,nullptr);
        if(file==INVALID_HANDLE_VALUE) return false;
        Handle lock(file,CloseHandle);
        FILE_ATTRIBUTE_TAG_INFO info{};
        FILE_ID_INFO id{};
        constexpr FILE_ID_128 empty{};
        if(GetFileType(file)!=FILE_TYPE_DISK ||
           !GetFileInformationByHandleEx(file,FileAttributeTagInfo,&info,sizeof(info)) || !directory(info.FileAttributes) ||
           !GetFileInformationByHandleEx(file,FileIdInfo,&id,sizeof(id)) ||
           !std::memcmp(&id.FileId,&empty,sizeof(empty)) ||
           (!ids.empty() && id.VolumeSerialNumber!=ids.front().VolumeSerialNumber)) return false;
        parents.push_back(std::move(lock));
        ids.push_back(id);
        if(end>=path.size()) break;
        end=path.find(L'\\',end+1);
    }
    target.ids=std::move(ids);
    if(keep)*keep=std::move(parents);
    return true;
}
} // namespace detail

// Worker-safe snapshot recheck: no HWND, COM, Shell, or clipboard access.
inline bool same_folder(const Target& initial) noexcept {
    try {
        if(initial.ids.empty()) return false;
        Target now;
        now.path=initial.path;
        return detail::identify(now) && detail::same_ids(initial,now);
    } catch(...) {return false;}
}

namespace detail {
inline bool list_background(CONTROLTYPEID type,int owner,DWORD pid){
    return type==UIA_ListControlTypeId && owner>0 && DWORD(owner)==pid;
}

// A frame can have several ShellWindows registrations (one per tab). Never
// take the first path for a matching frame or use the foreground window.
template<class Shell>
inline bool inspect(Shell& shell,POINT pt,const Target* initial,Target& out){
    out={};
    Target t;
    if(initial){
        if(initial->ids.empty()) return false;
        t.root=initial->root; t.view=initial->view; t.pid=initial->pid; t.surface=initial->surface;
    } else if(!shell.locate(pt,t)) return false;
    if(!shell.valid(t,pt,!initial)) return false;
    if(!initial && (!shell.blank(t,pt) || !shell.valid(t,pt,true))) return false;
    bool found=false;
    auto visit=[&](HWND root,HWND view,DWORD pid,bool visible,auto read){
        if(root!=t.root || !visible || view!=t.view) return true;
        if(pid!=t.pid || found) return false;
        found=true;
        return read(t.path);
    };
    if(!shell.enumerate(t.root,visit) || !found || (initial && t.path!=initial->path) ||
       !identify(t) || (initial && !same_ids(*initial,t)) || !shell.valid(t,pt,!initial)) return false;
    out=std::move(t);
    return true;
}

using Microsoft::WRL::ComPtr;
inline DWORD owner(HWND w){
    DWORD pid=0;
    return w && GetWindowThreadProcessId(w,&pid) ? pid : 0;
}
inline bool named(HWND w,const wchar_t* name){
    wchar_t cls[64]{};
    return w && GetClassNameW(w,cls,64)>0 && std::wstring_view(cls)==name;
}
inline bool inside(HWND w,POINT pt){
    RECT rect{};
    return IsWindowVisible(w) && IsWindowEnabled(w) && GetClientRect(w,&rect) &&
           ScreenToClient(w,&pt) && PtInRect(&rect,pt);
}
inline bool frame(const Target& t,POINT pt){
    return t.root && t.view && t.surface && t.pid && t.pid!=GetCurrentProcessId() &&
        (named(t.root,L"CabinetWClass") || named(t.root,L"ExploreWClass")) &&
        named(t.view,L"SHELLDLL_DefView") &&
        (named(t.surface,L"DirectUIHWND") || named(t.surface,L"SysListView32")) &&
        GetAncestor(t.surface,GA_ROOT)==t.root && IsChild(t.view,t.surface) && IsChild(t.root,t.view) &&
        owner(t.root)==t.pid && owner(t.view)==t.pid && owner(t.surface)==t.pid &&
        !IsIconic(t.root) && inside(t.root,pt) && inside(t.view,pt) && inside(t.surface,pt);
}
inline bool explorer_process(DWORD pid){
    std::unique_ptr<void,decltype(&CloseHandle)> process(
        OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION,FALSE,pid),CloseHandle);
    wchar_t image[MAX_PATH]{}, dir[MAX_PATH]{};
    DWORD n=MAX_PATH;
    UINT length=GetWindowsDirectoryW(dir,MAX_PATH);
    if(!process || !length || length>=MAX_PATH || !QueryFullProcessImageNameW(process.get(),0,image,&n)) return false;
    return CompareStringOrdinal(image,-1,(std::wstring(dir)+L"\\explorer.exe").c_str(),-1,TRUE)==CSTR_EQUAL;
}

inline bool folder(IShellView* active,std::wstring& path){
    ComPtr<IFolderView> view;
    ComPtr<IPersistFolder2> folder;
    if(active->QueryInterface(IID_PPV_ARGS(&view))!=S_OK || !view ||
       view->GetFolder(IID_PPV_ARGS(&folder))!=S_OK || !folder) return false;
    PIDLIST_ABSOLUTE raw=nullptr;
    HRESULT hr=folder->GetCurFolder(&raw);
    std::unique_ptr<void,decltype(&CoTaskMemFree)> pidl(raw,CoTaskMemFree);
    if(hr!=S_OK || !raw || !raw->mkid.cb) return false;
    PWSTR name=nullptr;
    hr=SHGetNameFromIDList(raw,SIGDN_FILESYSPATH,&name);
    std::unique_ptr<void,decltype(&CoTaskMemFree)> memory(name,CoTaskMemFree);
    if(hr!=S_OK || !name || !*name) return false;
    path=name;
    return true;
}

struct WindowsShell {
    static bool locate(POINT pt,Target& t){
        t.surface=WindowFromPoint(pt);
        if(!t.surface) return false;
        t.root=GetAncestor(t.surface,GA_ROOT);
        if(!named(t.root,L"CabinetWClass") && !named(t.root,L"ExploreWClass")) return false;
        t.pid=owner(t.root);
        for(HWND w=GetAncestor(t.surface,GA_PARENT); w && w!=t.root; w=GetAncestor(w,GA_PARENT)){
            if(named(w,L"SHELLDLL_DefView")){ t.view=w; return frame(t,pt); }
        }
        return false;
    }
    static bool valid(const Target& t,POINT pt,bool release){
        return frame(t,pt) && (!release || WindowFromPoint(pt)==t.surface) && explorer_process(t.pid);
    }
    // DirectUI uses the same HWND for items and blank space. Require a positive
    // list hit, never walk up from a file, folder, column header or scrollbar.
    static bool blank(const Target& t,POINT pt){
        ComPtr<IUIAutomation> automation;
        ComPtr<IUIAutomationElement> item;
        CONTROLTYPEID type=0;
        int pid=0;
        return CoCreateInstance(__uuidof(CUIAutomation),nullptr,CLSCTX_INPROC_SERVER,
                   IID_PPV_ARGS(&automation))==S_OK && automation &&
            automation->ElementFromPoint(pt,&item)==S_OK && item &&
            item->get_CurrentProcessId(&pid)==S_OK && item->get_CurrentControlType(&type)==S_OK &&
            list_background(type,pid,t.pid);
    }
    template<class Visit> static bool enumerate(HWND root,Visit visit){
        // Activation is deliberately downstream of native hit, process and
        // visibility checks, including on the post-confirmation path.
        ComPtr<IShellWindows> windows;
        long count=0;
        if(CoCreateInstance(CLSID_ShellWindows,nullptr,CLSCTX_LOCAL_SERVER,IID_PPV_ARGS(&windows))!=S_OK ||
           !windows || windows->get_Count(&count)!=S_OK || count<=0) return false;
        for(long i=0;i<count;++i){
            VARIANT index{};
            index.vt=VT_I4; index.lVal=i;
            ComPtr<IDispatch> dispatch;
            ComPtr<IWebBrowser2> web;
            SHANDLE_PTR handle=0;
            if(windows->Item(index,&dispatch)!=S_OK || !dispatch || dispatch.As(&web)!=S_OK ||
               !web || web->get_HWND(&handle)!=S_OK || !handle) return false;
            HWND browserWindow=reinterpret_cast<HWND>(handle);
            if(browserWindow!=root && GetAncestor(browserWindow,GA_ROOT)!=root) continue;
            ComPtr<IServiceProvider> services;
            ComPtr<IShellBrowser> browser;
            ComPtr<IShellView> view;
            HWND hwnd=nullptr;
            if(dispatch.As(&services)!=S_OK || !services ||
               services->QueryService(SID_STopLevelBrowser,IID_PPV_ARGS(&browser))!=S_OK || !browser ||
               browser->QueryActiveShellView(&view)!=S_OK || !view ||
               view->GetWindow(&hwnd)!=S_OK || !hwnd || GetAncestor(hwnd,GA_ROOT)!=root) return false;
            if(!visit(root,hwnd,owner(hwnd),IsWindowVisible(hwnd)!=FALSE,
                [&](std::wstring& path){return folder(view.Get(),path);})) return false;
        }
        long after=0;
        return windows->get_Count(&after)==S_OK && count==after;
    }
};
} // namespace detail

inline bool candidate(POINT pt){
    Target t;
    return detail::WindowsShell::locate(pt,t);
}

// UI STA, physical screen point from the button release, not GetCursorPos().
inline bool resolve(POINT pt,Target& out) noexcept {
    detail::WindowsShell shell;
    try {return detail::inspect(shell,pt,nullptr,out);}
    catch(...) {out={}; return false;}
}
inline bool unchanged(const Target& initial,POINT pt) noexcept {
    detail::WindowsShell shell;
    Target now;
    try {return detail::inspect(shell,pt,&initial,now);}
    catch(...) {return false;}
}
} // namespace explorer_target
