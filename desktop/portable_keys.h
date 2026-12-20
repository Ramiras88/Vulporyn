#pragma once
#include "keys.h"
#include <string_view>

namespace portable_keys {
using namespace keys;
using Part=std::string_view;
// Stable wire IDs in keys::Id order. Never serialize translated menu labels.
constexpr Part names[]={
    "Left","Right","Up","Down","next","prev","toggle",
    "tab1","tab2","tab3","tab4","tab5","tab6","tab7","tab8","tab9",
    "new","sh","rename","clone","horizontal","vertical","close_one","close_tab",
    "ssh","ssh_catalog","copy","selection","paste","paste2","paste3","history_up","history_down",
    "keys","profile_new","profile_edit","favorite","select_text","upload","paste_files","files",
    "compact","quick_copy","quick_paste","search","commands","fix","suggest"
};
static_assert(std::size(names)==Count && names[Power]=="new" && names[Cmd]=="sh");
constexpr struct {int key; Part text;} named[]={
    {VK_LEFT,"Left"},{VK_RIGHT,"Right"},{VK_UP,"Up"},{VK_DOWN,"Down"},
    {VK_PRIOR,"PgUp"},{VK_NEXT,"PgDn"},{VK_HOME,"Home"},{VK_END,"End"},
    {VK_INSERT,"Insert"},{VK_SPACE,"Space"},{VK_TAB,"Tab"},{VK_OEM_COMMA,","},{VK_OEM_PERIOD,"."}
};
inline int parse(Part s){
    if(s.empty()) return 0;
    int mods=0;
    auto take=[&](Part prefix,int bit){
        if(s.substr(0,prefix.size())==prefix){s.remove_prefix(prefix.size());mods|=bit;}
    };
    take("Ctrl+",C);take("Shift+",H);take("Alt+",A);
    if(s.size()==1 && ((s[0]>='A' && s[0]<='Z') || (s[0]>='0' && s[0]<='9'))) return mods|s[0];
    for(auto& k:named) if(s==k.text) return mods|k.key;
    if(s.size()<=3 && !s.empty() && s[0]=='F')
        for(int i=1;i<=12;++i) if(s.substr(1)==std::to_string(i)) return mods|(VK_F1+i-1);
    return -1;
}
inline bool overrideOne(Map& map,Part action,Part chord){
    auto pos=std::find(std::begin(names),std::end(names),action);
    if(pos==std::end(names)) return false;
    int id=int(pos-names),key=parse(chord);
    if(key==items[id].key || map[id]!=items[id].key || !valid(id,key,true)) return false;
    map[id]=key;return true;
}
inline bool validMap(const Map& map){
    // Check collisions only after all overrides, so swaps are independent of order.
    for(int i=0;i<Count;++i)
        if(!valid(i,map[i],true) || (map[i] && std::find(map.begin(),map.begin()+i,map[i])!=map.begin()+i)) return false;
    return true;
}
inline std::string format(int key){
    std::string s;
    if(!key) return s;
    if(key&C) s+="Ctrl+";
    if(key&H) s+="Shift+";
    if(key&A) s+="Alt+";
    int vk=key&255;
    for(auto& k:named) if(k.key==vk) return s.append(k.text);
    if(vk>=VK_F1 && vk<=VK_F12) return s+"F"+std::to_string(vk-VK_F1+1);
    return s+char(vk);
}
inline bool append(const Map& map,std::string& data){
    if(!validMap(map)) return false;
    for(int i=0;i<Count;++i) if(map[i]!=items[i].key){
        data+="K\t";data+=names[i];data+='\t';data+=format(map[i]);data+='\n';
    }
    return true;
}
} // namespace portable_keys
