// Included once by window.cpp. No startup hook, session pointer or shell text in the store.
extern "C" Tab* workspace_local(bool,int,int,const wchar_t*,size_t);
namespace spaces {
struct Pane {
  Text directory, profile, id;
  bool files = false;
};
struct Saved {
  Text title;
  bool cmd = false, split = false, bottom = false, second = false;
  int ratio = 500;
  Pane panes[2];
};
struct Entry {
  Text name;
  std::vector<Text> layout;
  std::vector<Saved> pages;
  int selected = 0;
};
struct Model {
  bool wide = false;
  std::vector<Entry> items;
  Text snapshot;
};
static bool failWith(Text& error, const Text& reason) { error = reason; return false; }
static bool validText(const Text& s) {
  if (s.empty()) return true;
  for (auto c : s)
    if (c < 32 || (c >= 127 && c <= 159) || (c >= 0x2028 && c <= 0x202e) ||
        (c >= 0x2066 && c <= 0x2069)) return false;
  return WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, s.data(), int(s.size()),
                             nullptr, 0, nullptr, nullptr) > 0;
}
static bool uniqueName(const Model& m, const Text& name) {
  if (name.empty() || name.size() > 64 || !validText(name) ||
      name.front() == L' ' || name.back() == L' ') return false;
  for (const auto& a : m.items)
    if (CompareStringOrdinal(a.name.c_str(), -1, name.c_str(), -1, TRUE) == CSTR_EQUAL) return false;
  return true;
}
static Text describe(const Saved& page, bool selected) {
  auto label = [&](int i) {
    const auto& p = page.panes[i];
    Text s = p.id.empty() ? (page.cmd ? L"CMD" : L"PowerShell") : L"SSH · " + p.profile;
    if (p.files) s += L" · файлы по запросу";
    if (page.split && page.second == bool(i)) s = L"• " + s;
    return s;
  };
  Text row = selected ? L"● " : L"";
  if (!page.title.empty()) row += page.title + L" · ";
  row += label(0);
  if (page.split) row += (page.bottom ? L"  ↕  " : L"  │  ") + label(1);
  return row;
}
// UTF-16LE: magic, mode, count, then length-delimited records. All variable
// lengths, flags, counts and indices are checked before use. Reject trailing data.
struct Reader {
  const Text& data;
  size_t at = 4;
  bool ok = true;
  int number(int max) {
    if (ok && at < data.size() && data[at] <= max) return data[at++];
    ok = false; return 0;
  }
  Text field(int max) {
    size_t n = number(max);
    if (!ok || n > data.size() - at) { ok = false; return {}; }
    auto s = data.substr(at, n); at += n;
    if (!validText(s)) ok = false;
    return s;
  }
};
static bool decode(const Text& data, Model& m) {
  if (data.compare(0, 4, L"VWS1")) return false;
  Reader r{data};
  m.wide = r.number(1) != 0;
  int count = r.number(32);
  for (int i = 0; i < count; ++i) {
    Entry e;
    e.name = r.field(64);
    if (!uniqueName(m, e.name)) return false;
    int n = r.number(32);
    if (!n) return false;
    e.selected = r.number(n - 1);
    for (int j = 0; j < n; ++j) {
      Saved t;
      t.title = r.field(64);
      t.cmd = r.number(1) != 0;
      t.split = r.number(1) != 0;
      if (t.split) {
        t.bottom = r.number(1) != 0;
        t.second = r.number(1) != 0;
        t.ratio = r.number(999);
        if (!t.ratio) return false;
      }
      for (int k = 0; k <= int(t.split); ++k) {
        auto& p = t.panes[k];
        p.files = r.number(1) != 0;
        p.id = r.field(64);
        if (p.id.empty()) p.directory = r.field(259);
        else {
          p.profile = r.field(256);
          if (p.profile.empty() || p.id.size() != 64 ||
              p.id.find_first_not_of(L"0123456789abcdef") != Text::npos) return false;
        }
        if (!r.ok) return false;
      }
      e.layout.push_back(describe(t, j == e.selected));
      e.pages.push_back(std::move(t));
    }
    m.items.push_back(std::move(e));
  }
  return r.ok && r.at == data.size();
}
static Text encode(const Model& m) {
  Text s = L"VWS1";
  auto num = [&](size_t n) { s += wchar_t(n); };
  auto field = [&](const Text& value) { num(value.size()); s += value; };
  num(m.wide); num(m.items.size());
  for (const auto& e : m.items) {
    field(e.name); num(e.pages.size()); num(e.selected);
    for (const auto& t : e.pages) {
      field(t.title); num(t.cmd); num(t.split);
      if (t.split) { num(t.bottom); num(t.second); num(t.ratio); }
      for (int i = 0; i <= int(t.split); ++i) {
        const auto& p = t.panes[i];
        num(p.files); field(p.id); field(p.id.empty() ? p.directory : p.profile);
      }
    }
  }
  return s;
}
#ifdef VP_PORTABLE
static Text sessionOnly;
#endif
static bool readDisk(const Text& file, Text& bytes) {
#ifdef VP_PORTABLE
  if(portable::active()){bytes=sessionOnly;return true;}
#endif
  if (file.empty()) return false;
  HANDLE f = CreateFileW(file.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                         nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
  if (f == INVALID_HANDLE_VALUE) {
    auto code = GetLastError();
    return code == ERROR_FILE_NOT_FOUND || code == ERROR_PATH_NOT_FOUND;
  }
  BY_HANDLE_FILE_INFORMATION info{};
  bool ok = GetFileInformationByHandle(f, &info) && !(info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT)
            && !info.nFileSizeHigh && info.nFileSizeLow >= 12 && info.nFileSizeLow <= 2097152
            && !(info.nFileSizeLow % 2);
  if (ok) {
    bytes.resize(info.nFileSizeLow / 2);
    DWORD n = 0;
    ok = ReadFile(f, bytes.data(), info.nFileSizeLow, &n, nullptr) && n == info.nFileSizeLow;
  }
  CloseHandle(f);
  return ok;
}
static bool load(Model& model, Text& error) {
  error.clear();
  Model next;
  if (!readDisk(path(false), next.snapshot) || (!next.snapshot.empty() && !decode(next.snapshot, next)))
    return failWith(error, L"Не удалось прочитать workspaces.v1. Файл не изменён.");
  model = std::move(next);
  return true;
}
static bool commit(Model& m, const Model& edit, Text& error) {
  error.clear();
  Model next;
  next.snapshot = encode(edit);
  if (next.snapshot.size() > 1048576 || !decode(next.snapshot, next))
    return failWith(error, L"Проверьте длину имён и параметры вкладок.");
#ifdef VP_PORTABLE
  if(portable::active()) {
    if(sessionOnly!=m.snapshot) return failWith(error,L"Список изменился. Откройте его заново.");
    sessionOnly=next.snapshot;
    m=std::move(next);
    return true;
  }
#endif
  Text file = path(true), previous;
  if (file.empty()) return failWith(error, L"Нет доступа к папке настроек.");
  Text lock = file + L".lock";
  Text temp = file + L"." + std::to_wstring(GetCurrentProcessId()) + L"." + std::to_wstring(GetTickCount64()) + L".tmp";
  HANDLE guard = CreateFileW(lock.c_str(), GENERIC_WRITE, 0, nullptr, OPEN_ALWAYS,
                             FILE_FLAG_DELETE_ON_CLOSE | FILE_FLAG_OPEN_REPARSE_POINT, nullptr);
  if (guard == INVALID_HANDLE_VALUE) return failWith(error, L"Файл занят. Повторите сохранение.");
  bool current = readDisk(file, previous) && previous == m.snapshot;
  bool ok = false;
  if (current) {
    HANDLE f = CreateFileW(temp.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr);
    if (f != INVALID_HANDLE_VALUE) {
      DWORD n = 0, size = DWORD(next.snapshot.size() * sizeof(wchar_t));
      ok = WriteFile(f, next.snapshot.data(), size, &n, nullptr) && n == size && FlushFileBuffers(f);
      CloseHandle(f);
      ok = ok && MoveFileExW(temp.c_str(), file.c_str(), MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH);
      if (!ok) DeleteFileW(temp.c_str());
    }
  }
  CloseHandle(guard);
  if (!ok) return failWith(error, current ? L"Не удалось сохранить рабочие пространства." : L"Файл изменился. Откройте список заново.");
  m = std::move(next);
  return true;
}
static bool setWide(Model& m, bool wide, Text& error) {
  Model edit = m; edit.wide = wide;
  return commit(m, edit, error);
}
static bool erase(Model& m, int i, Text& error) {
  if (i < 0 || i >= int(m.items.size())) return failWith(error, L"Выберите пространство.");
  Model edit = m; edit.items.erase(edit.items.begin() + i);
  return commit(m, edit, error);
}
static bool save(Model& m, const Text& name, Text& error) {
  if (!uniqueName(m, name)) return failWith(error, L"Укажите уникальное имя до 64 символов.");
  if (m.items.size() >= 32 || tabs.empty() || tabs.size() > 32)
    return failWith(error, L"Не более 32 пространств и 32 вкладок в каждом.");
  Entry e; e.name = name; e.selected = active;
  std::vector<Profile> refs;
  for (const auto& page : tabs) {
    Saved t;
    t.title = page.name; t.cmd = page.cmd; t.split = page.other != nullptr;
    t.bottom = page.bottom; t.second = page.second;
    t.ratio = std::clamp(int(std::lround(1000 * page.fraction)), 1, 999);
    for (int k = 0; k <= int(t.split); ++k) {
      auto& p = t.panes[k];
      Tab* live = k ? page.other : page.p;
      p.files = files_workspace_panel(live);
      if (const auto& host = page.host[k]) {
        p.profile = host.name; p.id = host.profileId;
        refs.push_back({p.id, p.profile});
      } else p.directory = directory_hint(live, false);
    }
    e.pages.push_back(std::move(t));
  }
  if (!resolve(refs) || std::any_of(refs.begin(), refs.end(), [](const auto& p){return p.address.empty();}))
    return failWith(error, L"Сначала сохраните SSH-подключения в менеджере. Проверьте изменённые или повторяющиеся профили.");
  Model edit = m; edit.items.push_back(std::move(e));
  return commit(m, edit, error);
}
static bool restore(HWND owner, Model& m, int index, Text& error) {
  error.clear();
  if (index < 0 || index >= int(m.items.size())) return failWith(error, L"Выберите пространство.");
  // Do not keep references into the chooser or the tab vector across a modal dialog.
  const Entry e = m.items[index];
  const Text snapshot = m.snapshot;
  std::vector<Profile> refs;
  for (const auto& t : e.pages)
    for (const auto& p : t.panes) if (!p.id.empty()) refs.push_back({p.id, p.profile});
  if (!resolve(refs)) return failWith(error, L"Проверьте файл SSH-профилей и повторяющиеся подключения.");
  auto target = [&](const Pane& pane) -> const Profile* {
    for (const auto& ref : refs) if (pane.id == ref.id && pane.profile == ref.name) return &ref;
    return nullptr;
  };
  std::vector<int> ready;
  std::vector<Text> hosts;
  Text skipped;
  for (int i = 0; i < int(e.pages.size()); ++i) {
    const auto& t = e.pages[i];
    bool missing = false;
    for (const auto& p : t.panes) if (!p.id.empty()) {
      auto ref = target(p);
      if (!ref || ref->address.empty()) {
        skipped += L"\nВкладка " + std::to_wstring(i+1) + L": " + p.profile.substr(0,48);
        missing = true;
      }
    }
    if (missing) continue; // never turn a missing SSH pane into a local terminal
    ready.push_back(i);
    for (const auto& p : t.panes) if (auto ref = target(p)) hosts.push_back(ref->address);
  }
  if (!skipped.empty()) {
    Text warning = L"Профили удалены или изменены. Вкладки будут пропущены:" + skipped.substr(0, 420);
    if (ready.empty()) return failWith(error, warning);
    if (MessageBoxW(owner, (warning+L"\n\nДобавить остальные вкладки?").c_str(), L"Рабочие пространства",
                    MB_YESNO | MB_DEFBUTTON2 | MB_ICONWARNING) != IDYES || owner != wnd.load()) return false;
  }
  // Review every endpoint before creating even the first shell. Cancel is side-effect free.
  for (size_t i = 0; i < hosts.size();) {
    Text prompt = L"Открыть новые подключения SSH?\n";
    do { prompt += L"\n" + hosts[i++]; } while (i < hosts.size() && i%8 && prompt.size()+hosts[i].size()<700);
    if (i < hosts.size()) prompt += L"\n\nДалее — остальные адреса. Подключения пока не начнутся.";
    if (MessageBoxW(owner, prompt.c_str(), L"Рабочие пространства · SSH",
                    MB_YESNO | MB_DEFBUTTON2 | MB_ICONQUESTION) != IDYES || owner != wnd.load()) return false;
  }
  if (!IsWindow(owner) || owner != wnd.load() || tabs.empty()) return false;
  Text current;
  if (!readDisk(path(false), current) || current != snapshot)
    return failWith(error, L"Пространство изменилось. Откройте список заново.");
  if (!refs.empty()) {
    std::vector<Profile> check;
    for (const auto& ref : refs) check.push_back({ref.id, ref.name});
    if (!resolve(check)) return failWith(error, L"Проверьте SSH-профили.");
    for (size_t i = 0; i < refs.size(); ++i)
      if (refs[i].address != check[i].address) return failWith(error, L"Профили изменились. Откройте список заново.");
  }
  int firstNew = int(tabs.size()), focus = firstNew;
  Text notices;
  for (int i : ready) {
    const auto& t = e.pages[i];
    Page page{nullptr, t.cmd};
    page.name = t.title; page.second = t.second; page.bottom = t.bottom;
    page.fraction = t.ratio / 1000.f;
    for (int k = 0; k <= int(t.split); ++k) {
      const auto& p = t.panes[k];
      Tab*& out = k ? page.other : page.p;
      if (auto ref = target(p)) {
        page.host[k] = {ref->name, ref->address, ref->color, ref->auth, ref->id};
        page.host[k].catalogKey = ref->key;
        if (!page.host[k].refreshPolicy()) break;
        page.viewOnly |= page.host[k].guard;
        out = ssh_new(ref->address.c_str(), ref->auth, ref->key.c_str(), cols, rows);
        if (ref->auth == 2 && !page.host[k].guard) page.host[k].retrying.bind(retryToken(ref->id));
      } else if (p.id.empty()) {
        if (!p.directory.empty()) {
          out = workspace_local(t.cmd, cols, rows, p.directory.c_str(), p.directory.size());
          if (!out) notices += L"\nПапка недоступна: " + p.directory;
        }
        if (!out) out = create_tab(t.cmd, cols, rows);
      }
      if (!out) break;
    }
    if (!page.p || (t.split && !page.other)) {
      if (page.p) close_tab(page.p);
      notices += L"\nНе удалось запустить вкладку " + std::to_wstring(i+1);
      continue;
    }
    if (i == e.selected) focus = int(tabs.size());
    tabs.push_back(std::move(page));
  }
  error = notices.empty() ? Text{} : notices.substr(1, 600);
  if (int(tabs.size()) == firstNew) return false;
  active = focus;
  layout(owner);
  return true;
}
} // namespace spaces