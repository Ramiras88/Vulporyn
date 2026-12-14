#pragma once
#include <tlhelp32.h>
#include <shellapi.h>
#include <winternl.h>
// Only the one direct system OpenSSH child of this pane's shell is eligible.
// A process handle, not a PID, pins its lifetime through the Send click.
struct ManualGuard {
    HANDLE h=nullptr;
    ~ManualGuard(){if(h && h!=INVALID_HANDLE_VALUE) CloseHandle(h);}
};
extern "C" HANDLE find_interactive_ssh(DWORD parent,wchar_t* out,int capacity) noexcept {
    try {
        ManualGuard snapshot{CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS,0)};
        PROCESSENTRY32W e{};e.dwSize=sizeof(e);DWORD pid=0;
        if(!Process32FirstW(snapshot.h,&e))return nullptr;
        do { if(e.th32ParentProcessID==parent && !_wcsicmp(e.szExeFile,L"ssh.exe")){
            if(pid)return nullptr;pid=e.th32ProcessID;
        }}while(Process32NextW(snapshot.h,&e));
        if(!pid||GetLastError()!=ERROR_NO_MORE_FILES)return nullptr;
        ManualGuard child{OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION|SYNCHRONIZE,FALSE,pid)};
        wchar_t exe[1024],dir[1024];DWORD n=1024;
        auto len=GetSystemDirectoryW(dir,1024);
        if(!len||len>=1024||!QueryFullProcessImageNameW(child.h,0,exe,&n)||
           _wcsicmp(exe,(std::wstring(dir)+L"\\OpenSSH\\ssh.exe").c_str()))return nullptr;
        if(out){
            // ProcessCommandLineInformation returns a counted local UNICODE_STRING.
            using Query=LONG(NTAPI*)(HANDLE,ULONG,PVOID,ULONG,PULONG);
            auto query=reinterpret_cast<Query>(GetProcAddress(GetModuleHandleW(L"ntdll.dll"),"NtQueryInformationProcess"));
            std::vector<unsigned char> data(65536+sizeof(UNICODE_STRING));ULONG got=0;
            if(!query||query(child.h,60,data.data(),ULONG(data.size()),&got)<0||got<sizeof(UNICODE_STRING)||got>data.size())return nullptr;
            auto s=reinterpret_cast<UNICODE_STRING*>(data.data());auto ptr=reinterpret_cast<uintptr_t>(s->Buffer);auto base=reinterpret_cast<uintptr_t>(data.data());
            if(!s->Length||s->Length%2||ptr<base+sizeof(*s)||ptr>base+got||s->Length>base+got-ptr||s->Length/2>=capacity)return nullptr;
            memcpy(out,s->Buffer,s->Length);out[s->Length/2]=0;
        }
        if(WaitForSingleObject(child.h,0)!=WAIT_TIMEOUT)return nullptr;
        HANDLE result=child.h;child.h=nullptr;return result;
    } catch(...){return nullptr;}
}
