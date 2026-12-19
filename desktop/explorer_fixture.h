#pragma once
// Isolated tests ONLY. In a disposable source copy rename explorer_target.h
// to explorer_real.h, and put this file at explorer_target.h. Never ship it.
// Keep production path validation, identities, queue and data transfer intact.
#define explorer_target production_explorer
#include "explorer_real.h"
#undef explorer_target
namespace explorer_target {
using Target=production_explorer::Target;
using production_explorer::same_folder;
inline bool fixture(HWND w){
    wchar_t cls[64]{},title[64]{};
    return w && GetClassNameW(w,cls,64) &&
        (!lstrcmpiW(cls,L"STATIC") || !lstrcmpiW(cls,L"PrivateFilesHitTest") || !lstrcmpiW(cls,L"VP_FixtureDrop")) &&
        GetWindowTextW(w,title,64) && !lstrcmpW(title,L"VulporynFixtureDrop");
}
inline bool candidate(POINT pt){return fixture(WindowFromPoint(pt));}
inline bool resolve(POINT pt,Target& t){
    HWND w=WindowFromPoint(pt);
    if(!fixture(w))return false;
    wchar_t path[MAX_PATH]{};
    auto n=GetEnvironmentVariableW(L"VULPORYN_TEST_EXPORT",path,MAX_PATH);
    if(n<4 || n>=MAX_PATH || path[0]!=L'D' || path[1]!=L':')return false;
    t.root=t.view=t.surface=w;t.path=path;
    return GetWindowThreadProcessId(w,&t.pid) && t.pid && production_explorer::detail::identify(t);
}
inline bool unchanged(const Target& t,POINT){
    DWORD pid=0;
    return fixture(t.root) && GetWindowThreadProcessId(t.root,&pid) && pid==t.pid && same_folder(t);
}
}
