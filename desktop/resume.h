#pragma once
#include <atomic>
#include <mutex>
#include <string>

namespace continuation {
// No disk history. A checkpoint belongs to a single live worker, not a tab index.
constexpr UINT Rebind=WM_APP+146;
enum Phase { Idle, Interrupted, Checking, Changed, Damaged, Destination, Restart };
struct Detail {
    std::wstring source, destination, name;
    unsigned long long bytes=0, size=0;
    int done=0, count=0;
    std::wstring previous,next;
};
struct Control {
    std::atomic<Phase> phase{Idle};
    std::mutex mutex;
    Detail detail;
    bool localSource=false;
    HANDLE source{}, destination{}; // borrowed from the job until its worker joins
    bool valid() const {
        return (!source || WaitForSingleObject(source,0)==WAIT_TIMEOUT) &&
               (!destination || WaitForSingleObject(destination,0)==WAIT_TIMEOUT);
    }
    Detail snapshot(){std::lock_guard<std::mutex> guard(mutex);return detail;}
};
// Only UI-initiated jobs opt in. Keep synchronous DLL/CLI callers noninteractive.
inline thread_local Control* current=nullptr;
struct Scope {
    Control* previous=current;
    explicit Scope(Control* c){current=c;}
    ~Scope(){current=previous;}
};
}