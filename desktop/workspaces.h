#pragma once
#include <string>
#include <vector>

namespace spaces {
using Text = std::wstring;
// Only the opaque identity is serialized. The key path is only resolved in
// memory from the SSH manager, during an explicit restore.
struct Profile {
  Text id, name, address, key;
  int auth = 0;
  unsigned color = 0;
};
Text identity(const Text& name, const Text& address, int auth, const Text& key);
Text path(bool create);
bool resolve(std::vector<Profile>& refs);
// Empty unless this exact, unique saved key profile has a current opt-in.
Text retryToken(const Text& id);
}