// Test fixture only. Inject AFTER <thread> in an isolated copy of files_ui.cpp.
// Real DragQueryFileW, synthetic CF_HDROP; never touch the user's clipboard.
#include <shlobj.h>
namespace test_clip {
static HGLOBAL block;
static bool flag(const wchar_t* name){return GetFileAttributesW(name)!=INVALID_FILE_ATTRIBUTES;}
static DWORD sequence(){return flag(L"sequence2")?2:1;}
static bool available(UINT fmt){return fmt==CF_HDROP && !flag(L"text-only");}
static bool open(HWND){return !block && !flag(L"busy");}
static HANDLE get(UINT fmt){
    if(!available(fmt) || flag(L"invalid"))return nullptr;
    wchar_t paths[4096]{};
    DWORD n=GetEnvironmentVariableW(L"VP42_TEST_HDROP",paths,4095);
    if(!n || n>=4095)return nullptr;
    std::replace(paths,paths+n,L'|',L'\0');
    block=GlobalAlloc(GHND,sizeof(DROPFILES)+(n+2)*sizeof(wchar_t));
    auto d=static_cast<DROPFILES*>(GlobalLock(block));if(!d)return nullptr;
    d->pFiles=sizeof(*d);d->fWide=TRUE;
    memcpy(d+1,paths,(n+2)*sizeof(wchar_t));GlobalUnlock(block);return block;
}
static void close(){if(block)GlobalFree(block);block=nullptr;}
}
#define GetClipboardSequenceNumber test_clip::sequence
#define IsClipboardFormatAvailable test_clip::available
#define OpenClipboard test_clip::open
#define GetKeyState(key) ((key)==VK_CONTROL && test_clip::flag(L"ctrl") ? -1 : 0)
#define GetClipboardData test_clip::get
#define CloseClipboard test_clip::close
