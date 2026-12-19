#pragma once
#include <cstdint>
#include <string>

namespace retry {
// Value-owned by one pane. No global pointer, timer or persisted attempt count.
class State {
  using Tick = std::uint64_t;
  enum class Phase { Off, Watching, Countdown, Manual } phase = Phase::Off;
  Tick deadline = 0;
public:
  std::wstring grant;
  void bind(const std::wstring &token) {
    grant = token;
    phase = grant.empty() ? Phase::Off : Phase::Watching;
    deadline = 0;
  }
  bool watching() const { return phase == Phase::Watching; }
  bool counting() const { return phase == Phase::Countdown; }
  void cancel() { phase = Phase::Manual; deadline = 0; }
  bool arm(const std::wstring &token, bool loss, bool safe, Tick now) {
    if (!watching()) return false;
    cancel();
    if (!loss || !safe || token != grant || token.empty()) return false;
    phase = Phase::Countdown;
    deadline = now + 10000;
    return true;
  }
  unsigned left(Tick now) const {
    return counting() && now < deadline ? unsigned((deadline - now + 999) / 1000) : 0;
  }
  bool take(Tick now, bool safe, const std::wstring &token) {
    if (!counting()) return false;
    if (safe && !token.empty() && token == grant && now < deadline) return false;
    const bool ready = safe && !token.empty() && token == grant && now >= deadline && now-deadline <= 2000;
    cancel(); // consume BEFORE launch, including a failed CreateProcess
    return ready;
  }
};
}
