// Native editor text tests; no GUI, SSH or clipboard.
#include "edit_text.h"
#include <cassert>
#include <iostream>
int main(){
    using namespace edittext;
    for(auto raw:{std::string(),std::string(u8"ё😀\n\n"),std::string(u8"\ufeffтест\r\nline\r\n"),std::string("no newline")}){
        Format f; std::wstring s;std::string out;
        assert(decode(raw,s,f));assert(encode(s,f,out));assert(out==raw);
    }
    for(auto raw:{std::string("\xff"),std::string("a\0b",3),std::string("a\rb"),std::string("a\nb\r\n"),std::string(1048577,'c')}){
        Format f; std::wstring s;assert(!decode(raw,s,f));
    }
    auto d=diff(L"a\r\nnew\r\nb\r\nc\r\n",L"a\r\nb\r\nc\r\n");
    assert(d.find(L"2  − new")!=d.npos && d.find(L"+ b")==d.npos && d.find(L"− c")==d.npos);
    auto large=diff(std::wstring(800000,L'x'),std::wstring(800000,L'y'));
    assert(large.size()<100000 && large.find(L'…')!=large.npos);
    assert(!diff(L"a\r\n",L"a").empty());
    std::cout<<"PASS UTF-8, BOM, LF/CRLF, malformed text, insertion, bounded diff and final newline\n";
}
