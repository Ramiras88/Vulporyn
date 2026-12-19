#pragma once
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <string>
#include <string_view>
#include <vector>
#include <algorithm>

namespace edittext {
constexpr size_t limit=1024*1024;
struct Format {bool bom=false,crlf=false;};
// Win32 multiline EDIT uses CRLF. Normalize only for display, never for comparison.
inline bool decode(const std::string& raw,std::wstring& screen,Format& f){
    f={};screen.clear();
    if(raw.size()>limit || raw.find('\0')!=raw.npos)return false;
    f.bom=raw.compare(0,3,"\xef\xbb\xbf")==0;
    int start=f.bom?3:0,n=int(raw.size())-start;
    if(!n)return true;
    std::wstring s(n,0);
    int count=MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,raw.data()+start,n,s.data(),n);
    if(!count)return false;
    s.resize(count);bool lf=false;
    for(size_t i=0;i<s.size();++i){
        if(s[i]==L'\r'){
            if(++i>=s.size() || s[i]!=L'\n' || lf)return false;
            f.crlf=true;screen+=L"\r\n";
        }else if(s[i]==L'\n'){
            if(f.crlf)return false;
            lf=true;screen+=L"\r\n";
        }else if(s[i]<32 && s[i]!=L'\t')return false;
        else screen+=s[i];
    }
    return true;
}
inline bool encode(const std::wstring& screen,Format f,std::string& raw){
    if(screen.size()>2*limit)return false;
    std::wstring s;s.reserve(screen.size());
    for(size_t i=0;i<screen.size();++i){
        auto c=screen[i];
        if(c==L'\r'){
            if(++i>=screen.size() || screen[i]!=L'\n')return false;
            if(f.crlf)s+=L'\r';
            s+=L'\n';
        }else if(c<32 && c!=L'\t')return false;
        else s+=c;
    }
    raw=f.bom?"\xef\xbb\xbf":"";
    if(s.empty())return true;
    int size=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,s.data(),int(s.size()),nullptr,0,nullptr,nullptr);
    if(!size || raw.size()+size>limit)return false;
    auto offset=raw.size();raw.resize(offset+size);
    return WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,s.data(),int(s.size()),raw.data()+offset,size,nullptr,nullptr)==size;
}
using View=std::wstring_view;
inline std::vector<View> lines(View s){
    std::vector<View> result;
    for(;;){
        auto end=s.find(L"\r\n");result.push_back(s.substr(0,end));
        if(end==s.npos)break;
        s.remove_prefix(end+2);
    }
    return result;
}
// Skip equal runs. Align short insertions/deletions without an unbounded LCS matrix.
inline std::wstring diff(View server,View mine){
    auto a=lines(server),b=lines(mine);size_t i=0,j=0;
    std::wstring out;int rows=0;
    auto emit=[&](size_t k,View s,bool plus){
        out+=std::to_wstring(k+1)+(plus?L"  + ":L"  − ");
        size_t n=std::min<size_t>(s.size(),500);
        if(n<s.size() && IS_HIGH_SURROGATE(s[n-1]))--n;
        out.append(s.data(),n);if(n<s.size())out+=L'…';
        if(!n)out+=L"⟨пусто⟩";
        out+=L"\r\n";++rows;
    };
    while(i<a.size() || j<b.size()){
        if(i<a.size() && j<b.size() && a[i]==b[j]){++i;++j;continue;}
        if(rows>=300 || out.size()>60000){out+=L"… Показана часть отличий";break;}
        bool del=i<a.size(),add=j<b.size();
        if(del && add){
            for(size_t k=1;k<=32;++k){
                if(i+k<a.size() && a[i+k]==b[j]){add=false;break;}
                if(j+k<b.size() && b[j+k]==a[i]){del=false;break;}
            }
        }
        if(del){emit(i,a[i],false);++i;}
        if(add){emit(j,b[j],true);++j;}
    }
    return out;
}
}
