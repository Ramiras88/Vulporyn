#include "queue.h"
#include <cassert>
#include <iostream>
#include <vector>
using namespace vulporyn;
int main(){
    std::vector<std::shared_ptr<JobState>> rows;
    for(int i=0;i<4;i++)rows.push_back(std::make_shared<JobState>());
    auto s=schedule(rows,100);
    assert(s.active==2 && s.pending==2 && rows[0]->ready && rows[1]->ready && !rows[2]->ready);
    rows[0]->report(30,60);
    assert(!progress(rows,200).known);
    rows[1]->report(10,40);
    auto p=progress(rows,1100);
    assert(p.known && p.fraction==0.4 && p.rate==40);
    rows[2]->stop=true;rows[0]->result=1;
    s=schedule(rows,1200);
    assert(!rows[2]->ready && rows[3]->ready && rows[3]->start==1200);
    rows[2]->result=1;rows[3]->result=2;rows[1]->result=0;
    s=schedule(rows,1300);
    assert(!s.active && !s.pending && !progress(rows,1300).known);
    std::cout<<"PASS shared queue: FIFO, capacity, cancellation, weighted progress, idle\n";
}
