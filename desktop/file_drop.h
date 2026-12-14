#pragma once
// Included by window.cpp after pane geometry. Only copy is advertised to
// Explorer.
#include <ole2.h>
#include <shellapi.h>
#include <shobjidl.h>
extern "C" bool prepare_upload(const Tab *, HWND, const wchar_t *const *, int);
extern "C" bool upload_filter(MSG *);
extern "C" bool upload_can_close(HWND);
extern "C" bool manual_available(const Tab*);
namespace files {
static bool detected(Tab *tab){
  static Tab* last=nullptr;static ULONGLONG stamp=0;static bool found=false;
  if(tab!=last || GetTickCount64()-stamp>=250){last=tab;stamp=GetTickCount64();found=manual_available(tab);}
  return found;
}
using Paths = std::vector<std::wstring>;
static Tab *hover = nullptr;
static bool pathMode = false;
static Tab *target(POINT pt, bool path) {
  if (tabs.empty() || editor)
    return nullptr;
  float x = pt.x / scale, y = pt.y / scale;
  auto &p = tabs[active];
  if (y < barHeight || x < 0 || x >= W || y >= H || onDivider(p, x, y))
    return nullptr;
  bool second = paneAt(p, x, y);
  auto tab = second ? p.other : p.p;
  return tab && (path || p.host[second] || detected(tab)) && !stopped(tab) ? tab : nullptr;
}
static Paths read(HDROP drop) {
  Paths out;
  if (!drop)
    return out;
  UINT count = DragQueryFileW(drop, 0xffffffff, nullptr, 0);
  if (count > 65536)
    return {};
  out.reserve(count);
  size_t total = 0;
  for (UINT i = 0; i < count; i++) {
    UINT n = DragQueryFileW(drop, i, nullptr, 0);
    if (!n || n > 32767 || (total += n) > 8 * 1024 * 1024)
      return {};
    std::wstring s(n + 1, L'\0');
    if (DragQueryFileW(drop, i, s.data(), n + 1) != n)
      return {};
    s.resize(n);
    out.emplace_back(std::move(s));
  }
  return out;
}
static bool start(HWND h, Tab *t, const Paths &paths, bool path = false) {
  if (paths.empty() || tabs.empty() || !t)
    return false;
  auto &p = tabs[active];
  if ((p.p != t && p.other != t) || stopped(t))
    return false;
  if (path) {
    std::wstring s;
    for (const auto &item : paths) {
      if (item.find_first_of(L"\n\r\x1b\t\"") != std::wstring::npos ||
          s.size() + item.size() > 65532)
        return false;
      if (!s.empty())
        s += L" ";
      s += L"\"" + item + L"\"";
    }
    if (MessageBoxW(h,
                    L"Вставить локальный путь как текст без Enter? Это не "
                    L"загрузка на сервер. Проверьте строку перед выполнением.",
                    L"Vulporyn · Путь", MB_YESNO | MB_DEFBUTTON2) != IDYES)
      return false;
    if (tabs.empty() || (tabs[active].p != t && tabs[active].other != t) ||
        stopped(t))
      return false;
    send_text(t, s.data(), s.size(), true);
    return true;
  }
  std::vector<const wchar_t *> ptr;
  ptr.reserve(paths.size());
  for (auto &s : paths)
    ptr.push_back(s.c_str());
  if (!prepare_upload(t, h, ptr.data(), int(ptr.size()))) {
    fail(L"Не удалось определить адрес SSH. Для сложной конфигурации откройте сервер через Ctrl+K.");
    return false;
  }
  return true;
}
static void legacy(HWND h, HDROP drop) {
  POINT pt{};
  bool in = DragQueryPoint(drop, &pt) != FALSE;
  auto paths = read(drop);
  DragFinish(drop);
  bool path = GetKeyState(VK_SHIFT) < 0;
  if (in)
    start(h, target(pt, path), paths, path);
}
static void choose(HWND h, bool folder, bool clipboard) {
  if (tabs.empty() || (!tabs[active].remote() && !manual_available(cur())) || stopped(cur())) {
    fail(L"Сначала откройте нужное SSH-подключение.");
    return;
  }
  Tab *tab = cur();
  Paths paths;
  if (clipboard) {
    if (!OpenClipboard(h)) {
      fail(L"Буфер занят. Попробуйте ещё раз.");
      return;
    }
    paths = read((HDROP)GetClipboardData(CF_HDROP));
    CloseClipboard();
    if (paths.empty()) {
      fail(L"Скопируйте файлы или папки в Проводнике. Для обычного текста "
           L"используйте вставку текста.");
      return;
    }
  } else {
    ComPtr<IFileOpenDialog> dlg;
    if (FAILED(CoCreateInstance(CLSID_FileOpenDialog, nullptr,
                                CLSCTX_INPROC_SERVER,
                                IID_PPV_ARGS(dlg.GetAddressOf())))) {
      fail(L"Не удалось открыть окно выбора файлов.");
      return;
    }
    DWORD opts = 0;
    dlg->GetOptions(&opts);
    dlg->SetOptions(opts | FOS_FORCEFILESYSTEM | FOS_ALLOWMULTISELECT |
                    FOS_NOCHANGEDIR | FOS_DONTADDTORECENT |
                    FOS_NODEREFERENCELINKS |
                    (folder ? FOS_PICKFOLDERS : FOS_FILEMUSTEXIST));
    dlg->SetTitle(folder ? L"Загрузить папки по SFTP"
                         : L"Загрузить файлы по SFTP");
    dlg->SetOkButtonLabel(L"Далее");
    if (FAILED(dlg->Show(h)))
      return;
    ComPtr<IShellItemArray> list;
    DWORD count = 0;
    if (FAILED(dlg->GetResults(&list)) || FAILED(list->GetCount(&count)) ||
        count > 65536) {
      fail(L"Не удалось прочитать список объектов.");
      return;
    }
    for (DWORD i = 0; i < count; i++) {
      ComPtr<IShellItem> item;
      PWSTR name = nullptr;
      if (FAILED(list->GetItemAt(i, &item)) ||
          FAILED(item->GetDisplayName(SIGDN_FILESYSPATH, &name))) {
        fail(L"Выберите файлы на локальном диске.");
        return;
      }
      paths.emplace_back(name);
      CoTaskMemFree(name);
    }
  }
  start(h, tab, paths);
}
class Destination final : public IDropTarget {
  HWND h;
  LONG refs = 1;
  bool supported = false;
  FORMATETC fmt{CF_HDROP, nullptr, DVASPECT_CONTENT, -1, TYMED_HGLOBAL};
  void set(Tab *t, bool path) {
    if (t != hover || path != pathMode) {
      hover = t;
      pathMode = path;
      InvalidateRect(h, nullptr, FALSE);
    }
  }
  Tab *hit(POINTL p, bool path) {
    POINT pt{p.x, p.y};
    if (!IsWindowEnabled(h) || !ScreenToClient(h, &pt))
      return nullptr;
    return target(pt, path);
  }

public:
  explicit Destination(HWND window) : h(window) {}
  HRESULT STDMETHODCALLTYPE QueryInterface(REFIID id, void **out) override {
    if (!out)
      return E_POINTER;
    *out = nullptr;
    if (id != IID_IUnknown && id != IID_IDropTarget)
      return E_NOINTERFACE;
    *out = static_cast<IDropTarget *>(this);
    AddRef();
    return S_OK;
  }
  ULONG STDMETHODCALLTYPE AddRef() override {
    return InterlockedIncrement(&refs);
  }
  ULONG STDMETHODCALLTYPE Release() override {
    LONG n = InterlockedDecrement(&refs);
    if (!n)
      delete this;
    return n;
  }
  HRESULT STDMETHODCALLTYPE DragEnter(IDataObject *src, DWORD keys, POINTL p,
                                      DWORD *effect) override {
    supported = src && src->QueryGetData(&fmt) == S_OK;
    return DragOver(keys, p, effect);
  }
  HRESULT STDMETHODCALLTYPE DragOver(DWORD keys, POINTL p,
                                     DWORD *effect) override {
    bool path = (keys & MK_SHIFT) != 0;
    auto t = supported && (*effect & DROPEFFECT_COPY) ? hit(p, path) : nullptr;
    set(t, path);
    *effect = t ? DROPEFFECT_COPY : DROPEFFECT_NONE;
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE DragLeave() override {
    supported = false;
    set(nullptr, false);
    return S_OK;
  }
  HRESULT STDMETHODCALLTYPE Drop(IDataObject *src, DWORD keys, POINTL p,
                                 DWORD *effect) override {
    bool path = (keys & MK_SHIFT) != 0;
    auto t = hit(p, path);
    bool ok = t && hover == t && path == pathMode && supported &&
              (*effect & DROPEFFECT_COPY);
    DragLeave();
    *effect = DROPEFFECT_NONE;
    if (!ok || !src)
      return S_OK;
    STGMEDIUM data{};
    if (FAILED(src->GetData(&fmt, &data)))
      return S_OK;
    Paths paths;
    if (data.tymed == TYMED_HGLOBAL)
      paths = read((HDROP)data.hGlobal);
    ReleaseStgMedium(&data);
    if (hit(p, path) == t && start(h, t, paths, path))
      *effect = DROPEFFECT_COPY;
    return S_OK;
  }
};
static bool registered = false;
static void attach(HWND h) {
  auto d = new Destination(h);
  registered = SUCCEEDED(RegisterDragDrop(h, d));
  d->Release();
  if (!registered)
    DragAcceptFiles(h, TRUE);
}
static void detach(HWND h) {
  if (registered)
    RevokeDragDrop(h);
  else
    DragAcceptFiles(h, FALSE);
  hover = nullptr;
}
} // namespace files
