// Included once by window.cpp and the offline native fixture. No command lines,
// environment, prompt text or clipboard content are needed to pin the recipient.
#include <tlhelp32.h>
namespace command_target {
using Identity = std::pair<DWORD, ULONGLONG>;
struct Route {
  std::vector<Identity> processes;
  static ULONGLONG born(DWORD id) {
    HANDLE h = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | SYNCHRONIZE, FALSE, id);
    if (!h) return 0;
    FILETIME created{}, exited{}, kernel{}, user{};
    bool ok = GetProcessTimes(h, &created, &exited, &kernel, &user) &&
              WaitForSingleObject(h, 0) == WAIT_TIMEOUT;
    CloseHandle(h);
    return ok ? (ULONGLONG(created.dwHighDateTime) << 32) | created.dwLowDateTime : 0;
  }
  bool capture(DWORD root) {
    processes.clear();
    const auto start = root ? born(root) : 0;
    if (!start) return false;
    // Managed SSH owns the PTY; interactive SSH can instead be a child of
    // CMD, PowerShell or an intervening local shell. Compare the entire tree.
    std::vector<std::pair<DWORD, DWORD>> edges;
    {
      commands::disk::File snap(CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0));
      if (snap.h == INVALID_HANDLE_VALUE) return false;
      PROCESSENTRY32W e{};
      e.dwSize = sizeof(e);
      if (!Process32FirstW(snap.h, &e)) return false;
      do {
        edges.emplace_back(e.th32ParentProcessID, e.th32ProcessID);
      } while (Process32NextW(snap.h, &e));
      if (GetLastError() != ERROR_NO_MORE_FILES) return false;
    }
    std::vector<Identity> result{{root, start}};
    for (size_t i = 0; i < result.size(); ++i) {
      for (auto [parent, child] : edges) {
        if (parent != result[i].first || !child) continue;
        auto time = born(child);
        if (!time || result.size() >= 128) return false;
        if (time >= result[i].second) result.emplace_back(child, time);
      }
    }
    std::sort(result.begin(), result.end());
    processes.swap(result);
    return true;
  }
  bool matches(DWORD pid) const {
    Route current;
    return !processes.empty() && current.capture(pid) && current.processes == processes;
  }
};
// Position in physical screen pixels. Prefer the area immediately below the
// caret. Near the bottom open above it. A narrow split can borrow screen space.
inline RECT place(RECT pane, RECT work, LONG lineTop, LONG lineEnd,
                  LONG width, LONG height, LONG gap) {
  LONG x = pane.left + gap;
  if (pane.right - pane.left < width + 2 * gap && pane.left + pane.right > work.left + work.right)
    x = pane.right - width - gap;
  LONG y = lineEnd + gap;
  if (y + height > std::min(work.bottom, pane.bottom)) {
    const LONG above = lineTop - gap - height;
    if (above >= std::max(pane.top, work.top) ||
        (y + height > work.bottom && lineTop - work.top > work.bottom - lineEnd)) y = above;
  }
  x = std::clamp(x, work.left, std::max(work.left, work.right - width));
  y = std::clamp(y, work.top, std::max(work.top, work.bottom - height));
  return {x, y, x + width, y + height};
}
} // namespace command_target
