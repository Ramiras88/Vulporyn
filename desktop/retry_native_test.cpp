#include "retry.h"
#include <cassert>
#include <cstdio>
int main(){
    using retry::State;
    State off;
    assert(!off.arm(L"", true, true, 500));
    State s;
    s.bind(L"profile-grant");
    assert(!s.arm(L"profile-grant",false,true,500)); // live, clean or quick exit
    assert(!s.counting());
    s.bind(L"profile-grant");
    assert(!s.arm(L"changed",true,true,500));
    assert(!s.arm(L"profile-grant",true,true,501));
    s.bind(L"profile-grant");
    assert(!s.arm(L"profile-grant",true,false,500)); // locked or transfer running
    assert(!s.arm(L"profile-grant",true,true,501));
    s.bind(L"profile-grant");
    assert(s.arm(L"profile-grant",true,true,500));
    assert(s.left(500)==10 && s.left(10499)==1);
    assert(!s.take(10499,true,L"profile-grant"));
    assert(s.take(10500,true,L"profile-grant"));
    assert(!s.take(10501,true,L"profile-grant"));
    assert(!s.arm(L"profile-grant",true,true,22000)); // no retry of retry
    for(int cause=0;cause<4;cause++){
        s.bind(L"first");assert(s.arm(L"first",true,true,1));
        if(!cause) s.cancel();
        assert(!s.take(cause==3?40000:10001, cause!=1, cause==2?L"new":L"first"));
        assert(!s.counting() && !s.take(40001,true,L"first"));
    }
    puts("PASS retry: default off, consent rotation, blocked, 10 seconds, one shot, cancel, expiry");
}
