#pragma once
struct Tab;

// The context freezes the remote identity; null means unsupported/local.
// Strings are borrowed until the next begin or free. No Tab ownership transfer
// except the new client returned by join (index -1: just-created session).
extern "C" {
void* vp_mux_open(const Tab*);
void vp_mux_free(void*);
const wchar_t* vp_mux_host(void*);
// Actions: 0 list, 1 create, 2 terminate.
bool vp_mux_begin(void*,int action,int index,const wchar_t* name,const wchar_t* command);
// >=0 refreshed count; -1 busy, -2 unknown, -3 no tmux, -4 create failed,
// -5 stale/kill failed, -6 committed but refresh failed (never replay).
int vp_mux_poll(void*);
// Fields: 0 name, 1 path, 2 created (local), 3 attached client count.
const wchar_t* vp_mux_field(void*,int index,int field);
Tab* vp_mux_join(void*,int index,int cols,int rows);
}
