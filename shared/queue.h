#pragma once
#include <algorithm>
#include <atomic>
#include <memory>
#include <cstddef>

namespace vulporyn {
using Tick = unsigned long long;
constexpr std::size_t history_limit = 16;
constexpr int parallel_limit = 2;
// One scheduler thread owns result/start and list order. Workers publish counters.
struct JobState {
    Tick start = 0;
    int result = -1;
    std::atomic<Tick> bytes{0}, total{0};
    std::atomic<bool> ready{false}, stop{false};
    void report(Tick n, Tick size) { bytes=n; total=size; }
    double rate_at(Tick now) const {
        return start && result<0 && now>start ? 1000.*bytes.load()/(now-start) : 0.;
    }
};
struct Counts { int active=0, pending=0; };
template<class Jobs> Counts schedule(const Jobs& jobs, Tick now) {
    Counts c;
    for(auto& t:jobs) if(t->result<0 && t->start) ++c.active;
    for(auto& t:jobs) if(t->result<0 && !t->start){
        if(t->stop) continue;
        if(c.active<parallel_limit){
            ++c.active;
            t->start=std::max<Tick>(1,now);
            t->ready=true;
        }else ++c.pending;
    }
    return c;
}
struct Summary { bool known; double fraction, rate; };
template<class Jobs> Summary progress(const Jobs& jobs, Tick now) {
    double n=0, total=0, rate=0;
    bool known=true;
    for(auto& t:jobs) if(t->result<0 && t->start){
        auto size=t->total.load();
        if(!size) known=false;
        total+=double(size);
        n+=double(std::min(size,t->bytes.load()));
        rate+=t->rate_at(now);
    }
    known=known && total>0;
    return {known,known?n/total:0.,rate};
}
} // namespace vulporyn
