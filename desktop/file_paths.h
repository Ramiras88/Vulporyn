#pragma once
#include <windows.h>
#include <shellapi.h>
#include <string>
#include <vector>

namespace files {
using Paths = std::vector<std::wstring>;
// Borrowed HDROP: ownership stays with Explorer, OLE or the clipboard.
inline Paths read(HDROP drop) {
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
} // namespace files
