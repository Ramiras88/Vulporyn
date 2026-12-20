#pragma once
#include "keys.h"
#include <vector>

// Storage is deliberately independent of terminal sessions and input history.
namespace commands {
using S = std::wstring;
struct Item {
  S group, title, pattern;
  bool favorite = false;
};
using Items = std::vector<Item>;
inline Items examples() {
  return {{L"Docker", L"Логи контейнера", L"docker logs --tail {lines} {container}", true},
          {L"Система", L"Статус службы", L"systemctl status {service}", true},
          {L"Система", L"Свободное место", L"df -h"},
          {L"Docker", L"Контейнеры", L"docker ps -a"},
          {L"Сеть", L"Открытые порты", L"ss -lnt"},
          {L"Git", L"Ветка и изменения", L"git status -sb", true},
          {L"Система", L"Журнал службы", L"journalctl -u {service} -n {lines}"}};
}
inline S label(const S &key) {
  if (key == L"container") return L"Контейнер";
  if (key == L"lines") return L"Строк";
  if (key == L"service") return L"Служба";
  return key;
}
inline S initial(const S &key) {
  if (key == L"container") return L"api";
  if (key == L"lines") return L"50";
  if (key == L"service") return L"nginx";
  return {};
}
inline bool matches(const Item &item, const S &query) {
  if (query.empty()) return true;
  auto contains = [&](const S &s) {
    return FindStringOrdinal(FIND_FROMSTART, s.data(), int(s.size()),
                             query.data(), int(query.size()), TRUE) >= 0;
  };
  return contains(item.title) || contains(item.pattern) || contains(item.group);
}
inline bool singleLine(const S &s, size_t limit) {
  if (s.empty() || s.size() > limit || s.find_first_not_of(L' ') == S::npos) return false;
  for (size_t i = 0; i < s.size(); ++i) {
    unsigned c = s[i];
    if (IS_HIGH_SURROGATE(c)) {
      if (++i == s.size() || !IS_LOW_SURROGATE(s[i])) return false;
      c = 0x10000 + ((c - 0xd800) << 10) + unsigned(s[i]) - 0xdc00;
    } else if (IS_LOW_SURROGATE(c)) return false;
    // Disallow non-ASCII spaces, directional controls, invisible fillers,
    // variation selectors and private-use characters in both desktop clients.
    if (c < 32 || (c >= 0x7f && c <= 0xa0) || c == 0xad || c == 0x34f ||
        (c >= 0x600 && c <= 0x605) || c == 0x61c || c == 0x6dd || c == 0x70f ||
        c == 0x890 || c == 0x891 || c == 0x8e2 || c == 0x115f || c == 0x1160 ||
        c == 0x1680 || c == 0x17b4 || c == 0x17b5 || (c >= 0x180b && c <= 0x180f) ||
        (c >= 0x2000 && c <= 0x200f) || (c >= 0x2028 && c <= 0x202f) ||
        (c >= 0x205f && c <= 0x206f) || c == 0x2800 || c == 0x3000 || c == 0x3164 ||
        (c >= 0xe000 && c <= 0xf8ff) || (c >= 0xfe00 && c <= 0xfe0f) || c == 0xfeff ||
        c == 0xffa0 || (c >= 0xfff9 && c <= 0xfffb) || (c & 0xffff) >= 0xfffe ||
        c == 0x110bd || c == 0x110cd || (c >= 0x13430 && c <= 0x1343f) ||
        (c >= 0x1bca0 && c <= 0x1bca3) || (c >= 0x1d173 && c <= 0x1d17a) ||
        c >= 0xe0000) return false;
  }
  return true;
}
inline bool digit(wchar_t c) { return c >= L'0' && c <= L'9'; }
inline bool letter(wchar_t c) {
  return (c >= L'a' && c <= L'z') || (c >= L'A' && c <= L'Z') || c == L'_';
}
inline bool token(const S &name, const S &v) {
  if (v.empty() || v.size() > 128) return false;
  if (name == L"lines") return v.size() <= 6 && std::all_of(v.begin(), v.end(), digit);
  if (!letter(v.front()) && !digit(v.front())) return false;
  return std::all_of(v.begin(), v.end(), [](wchar_t c) {
    return letter(c) || digit(c) || c == L'.' || c == L'-';
  });
}
// Tokenize and render in a single pass. Substitution values are never reparsed.
inline bool expand(const S &pattern, std::vector<S> &names, const std::vector<S> *values,
                   S &text, S &error) {
  names.clear();
  error = L"Нужна одна строка до 1024 символов без управляющих знаков";
  if (!singleLine(pattern, 1024)) return false;
  for (size_t i = 0; i < pattern.size();) {
    wchar_t c = pattern[i++];
    if (c != L'{' && c != L'}') { text += c; continue; }
    if (i < pattern.size() && pattern[i] == c) { ++i; text += c; continue; }
    error = L"Параметр: {name}. Для скобок используйте {{ и }}";
    if (c == L'}') return false;
    auto end = pattern.find(L'}', i);
    if (end == S::npos || end <= i || end - i > 32 || !letter(pattern[i])) return false;
    S name = pattern.substr(i, end - i);
    if (!std::all_of(name.begin(), name.end(), [](wchar_t k){return letter(k) || digit(k);})) return false;
    i = end + 1;
    size_t index = std::find(names.begin(), names.end(), name) - names.begin();
    if (index == names.size()) {
      error = L"Допустимо не больше двух разных параметров";
      if (index == 2) return false;
      names.push_back(name);
    }
    if (values) {
      error = name == L"lines" ? L"Строк: введите от 1 до 6 цифр" :
          label(name) + L": латиница, цифры, _ и внутри имени . или -";
      if (index >= values->size() || !token(name, (*values)[index])) return false;
      text += (*values)[index];
      if (text.size() > 2048) { error = L"Команда длиннее 2048 символов"; return false; }
    }
  }
  if (values && names.size() != values->size()) { error = L"Проверьте параметры"; return false; }
  if (text.size() > 2048) { error = L"Команда длиннее 2048 символов"; return false; }
  error.clear();
  return true;
}
inline bool fields(const S &pattern, std::vector<S> &names, S &error) {
  S text;
  return expand(pattern, names, nullptr, text, error);
}
inline bool render(const S &pattern, const std::vector<S> &values, S &out, S &error) {
  std::vector<S> names;
  S text;
  if (!expand(pattern, names, &values, text, error)) { out.clear(); return false; }
  out.swap(text);
  return true;
}
inline bool valid(const Item &item, S &error) {
  if (!singleLine(item.group, 48) || !singleLine(item.title, 80)) {
    error = L"Укажите папку (до 48 символов) и название (до 80)";
    return false;
  }
  std::vector<S> names;
  return fields(item.pattern, names, error);
}
namespace disk {
constexpr DWORD limit = 1024 * 1024;
struct File {
  HANDLE h;
  explicit File(HANDLE value) : h(value) {}
  File(const File &) = delete;
  ~File() { if (h != INVALID_HANDLE_VALUE) CloseHandle(h); }
};
// Empty bytes mean *absent*. A zero-byte file is damaged, never an empty library.
inline bool read(const std::filesystem::path &path, std::string &bytes) {
  bytes.clear();
  File file(CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE,
                        nullptr, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, nullptr));
  if (file.h == INVALID_HANDLE_VALUE) {
    DWORD code = GetLastError();
    return code == ERROR_FILE_NOT_FOUND || code == ERROR_PATH_NOT_FOUND;
  }
  BY_HANDLE_FILE_INFORMATION info{};
  if (GetFileType(file.h) != FILE_TYPE_DISK || !GetFileInformationByHandle(file.h, &info) ||
      (info.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)) ||
      info.nFileSizeHigh || info.nFileSizeLow == 0 || info.nFileSizeLow > limit) return false;
  DWORD got = 0;
  bytes.resize(info.nFileSizeLow);
  return ReadFile(file.h, bytes.data(), info.nFileSizeLow, &got, nullptr) && got == bytes.size();
}
inline bool decode(const std::string &bytes, Items &items) {
  const int count = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes.data(), int(bytes.size()), nullptr, 0);
  if (count < 6) return false;
  S data(count, 0), error;
  if (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, bytes.data(), int(bytes.size()), data.data(), count) != count ||
      data.compare(0, 6, L"VPSN1\n") || data.back() != L'\n') return false;
  for (size_t pos = 6; pos < data.size();) {
    size_t end = data.find(L'\n', pos);
    if (items.size() >= 256 || end-pos < 7 || end-pos > 1156) return false;
    S line = data.substr(pos, end-pos);
    if ((line[0] != L'0' && line[0] != L'1') || line[1] != L'\t') return false;
    auto a = line.find(L'\t', 2);
    if (a == S::npos) return false;
    auto b = line.find(L'\t', a+1);
    if (b == S::npos) return false;
    Item item{line.substr(2, a-2), line.substr(a+1, b-a-1), line.substr(b+1), line[0] == L'1'};
    if (!valid(item, error)) return false;
    items.push_back(std::move(item));
    pos = end+1;
  }
  return true;
}
inline bool atomicWrite(const std::filesystem::path &path, const std::string &bytes) {
  const S temp = path.wstring() + L"." + std::to_wstring(GetCurrentProcessId()) + L".tmp";
  bool written = false;
  {
    File f(CreateFileW(temp.c_str(), GENERIC_WRITE, 0, nullptr, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, nullptr));
    if (f.h == INVALID_HANDLE_VALUE) return false;
    DWORD n = 0;
    written = WriteFile(f.h, bytes.data(), DWORD(bytes.size()), &n, nullptr) && n == bytes.size() && FlushFileBuffers(f.h);
  }
  if (written && MoveFileExW(temp.c_str(),path.c_str(),MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) return true;
  DeleteFileW(temp.c_str());
  return false;
}
} // namespace disk
struct Store {
  Items items;
  bool load(S &error) {
    ready = false;
    items.clear();
    error = L"Не удалось прочитать commands.v1. Файл не изменён";
#ifdef VP_PORTABLE
    if (portable::active()) {
      original = transient;
      if (original.empty()) items = examples();
      else if (!disk::decode(original, items)) return false;
      ready = true;
      error.clear();
      return true;
    }
#endif
    auto base = keys::path();
    if (base.empty()) return false;
    path = base.parent_path() / L"commands.v1";
    if (!disk::read(path, original)) return false;
    Items parsed;
    if (original.empty()) parsed = examples();
    else if (!disk::decode(original, parsed)) return false;
    items.swap(parsed);
    error.clear();
    ready = true;
    return true;
  }
  bool save(const Items &next, S &error) {
    if (!ready) { error = L"Откройте библиотеку заново"; return false; }
    if (next.size() > 256) { error = L"В библиотеке может быть не более 256 команд"; return false; }
    S text = L"VPSN1\n";
    for (const auto &item : next) {
      if (!valid(item, error)) return false;
      text += (item.favorite ? L"1\t" : L"0\t") + item.group + L'\t' + item.title + L'\t' + item.pattern + L'\n';
    }
    error = L"Не удалось сохранить команды";
    int n = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.data(), int(text.size()), nullptr, 0, nullptr, nullptr);
    if (n <= 0 || n > int(disk::limit)) return false;
    std::string bytes(n, 0), current;
    if (WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, text.data(), int(text.size()), bytes.data(), n, nullptr, nullptr) != n) return false;
#ifdef VP_PORTABLE
    if (portable::active()) {
      if (original != transient) return false;
      transient = original = bytes;
      items = next;
      error.clear();
      return true;
    }
#endif
    std::error_code ec;
    std::filesystem::create_directories(path.parent_path(), ec);
    if (ec) return false;
    const S guard = path.wstring() + L".lock";
    disk::File lock(CreateFileW(guard.c_str(), GENERIC_WRITE|DELETE, 0, nullptr, CREATE_NEW,
                                FILE_FLAG_DELETE_ON_CLOSE, nullptr));
    if (lock.h == INVALID_HANDLE_VALUE) { error = L"Библиотека занята. Повторите сохранение"; return false; }
    if (!disk::read(path, current) || current != original) {
      error = L"Файл изменился. Откройте библиотеку заново";
      return false;
    }
    if (!disk::atomicWrite(path, bytes)) return false;
    original.swap(bytes);
    items = next;
    error.clear();
    return true;
  }
private:
#ifdef VP_PORTABLE
  inline static std::string transient;
#endif
  bool ready = false;
  std::filesystem::path path;
  std::string original;
};
} // namespace commands
