// Included in ssh_ui.cpp. VPD1 is an allowlist, not the native VSH store.
namespace settings {
struct Data {
    int wide=0,left=0,log=1,view=0;
    Profiles hosts;
    keys::Map shortcuts=keys::defaults();
};
constexpr size_t limit=8388608;

// Count Unicode scalars, not UTF-16 units. Exclude controls, format characters,
// private-use ranges and separators other than plain space (Python isprintable).
bool fieldOK(const Str& s,size_t maximum){
    size_t n=0;
    for(size_t i=0;i<s.size();++i){
        unsigned c=s[i];
        if(IS_HIGH_SURROGATE(c)){
            if(++i==s.size() || !IS_LOW_SURROGATE(s[i])) return false;
            c=0x10000+((c-0xd800)<<10)+(s[i]-0xdc00);
        }
        if(++n>maximum || c<32 || (c>=127 && c<=160) || c==0xad || (c>=0x600 && c<=0x605) ||
           c==0x61c || c==0x6dd || c==0x70f || c==0x890 || c==0x891 || c==0x8e2 || c==0x1680 ||
           c==0x180e || (c>=0x2000 && c<=0x200f) || (c>=0x2028 && c<=0x202f) ||
           (c>=0x205f && c<=0x206f) || c==0x3000 || (c>=0xd800 && c<=0xf8ff) || c==0xfeff ||
           (c>=0xfff9 && c<=0xfffb) || c==0x110bd || c==0x110cd || (c>=0x13430 && c<=0x1343f) ||
           (c>=0x1bca0 && c<=0x1bca3) || (c>=0x1d173 && c<=0x1d17a) || (c>=0xe0000 && c<=0xe007f) ||
           c>=0xf0000 || (c&0xffff)>=0xfffe || (c>=0xfdd0 && c<=0xfdef)) return false;
    }
    return true;
}
bool tagsOK(const Str& raw){
    if(!fieldOK(raw,12*33-1) || raw.find_first_of(L"#,")!=Str::npos) return false;
    if(raw.empty()) return true;
    std::set<Str> seen;
    for(size_t start=0;;){
        auto end=raw.find(L' ',start);
        auto word=raw.substr(start,end-start);
        auto lower=folded(word);
        if(lower.empty() || !fieldOK(word,32) || !seen.insert(lower).second || seen.size()>12) return false;
        if(end==Str::npos) return true;
        start=end+1;
    }
}
// Match Linux's (user, lowercase host, numeric port) uniqueness rule. Do not
// collapse Windows profiles that share a destination and had distinct auth.
bool hostOK(const Profile& p,std::set<Str>& seen){
    if(!fieldOK(p.name,96) || !fieldOK(p.group,64) || !fieldOK(p.address,342) || !tagsOK(p.tags) ||
       unsigned(p.color)>=std::size(colors) || unsigned(p.environment)>=std::size(envNames) || !catalogOK(p)) return false;
    // Validate the endpoint as auto: never inspect a local identity file.
    const auto& address=p.address;
    auto at=address.find(L'@');
    // Linux permits a host without a login. Preserve that literal address;
    // the validator needs a user, but the manager must never infer one on connect.
    if(address.empty() || address.front()==L'.') return false;
    if(at==Str::npos){
        if(!ssh_valid((L"x@"+address).c_str(),0,L"")) return false;
    }else if(!ssh_valid(address.c_str(),0,L"")) return false;
    auto bracket=address.find(L']');
    auto colon=address.find(L':',bracket==Str::npos?0:bracket);
    if(colon!=Str::npos && address.size()-colon>6) return false;
    auto key=addressKey(address);
    return !key.empty() && seen.insert(key).second;
}
using Part=std::string_view;
bool number(Part s,int last,int& out){
    if(s.size()!=1 || s[0]<'0' || s[0]>'0'+last) return false;
    out=s[0]-'0';return true;
}
bool wideText(Part s,Str& out){
    if(s.empty()){out.clear();return true;}
    if(s.size()>4096) return false;
    out.resize(s.size());
    int n=MultiByteToWideChar(CP_UTF8,MB_ERR_INVALID_CHARS,s.data(),int(s.size()),out.data(),int(out.size()));
    out.resize(n);return n!=0;
}
constexpr Part hex="0123456789abcdef";
bool decodeNote(Part encoded,Str& out){
    if(encoded.size()>noteLimit*6 || encoded.size()%2) return false;
    std::string bytes;
    for(size_t i=0;i<encoded.size();i+=2){
        auto hi=hex.find(encoded[i]),lo=hex.find(encoded[i+1]);
        if(hi==Part::npos || lo==Part::npos) return false;
        bytes+=char(hi*16+lo);
    }
    return wideText(bytes,out);
}
bool decode(Part input,Data& data){
    if(input.empty() || input.size()>limit || input.back()!='\n') return false;
    bool header=true;
    int shortcuts=0;
    std::set<Str> seen;
    while(!input.empty()){
        auto lf=input.find('\n');
        auto row=input.substr(0,lf);
        input.remove_prefix(lf+1);
        std::array<Part,11> f{};
        size_t count=0;
        for(;;){
            if(count==f.size()) return false;
            auto tab=row.find('\t');
            f[count++]=row.substr(0,tab);
            if(tab==Part::npos) break;
            row.remove_prefix(tab+1);
        }
        if(header){
            if(count!=5 || f[0]!="VPD1" || !number(f[1],1,data.wide) || !number(f[2],1,data.left) ||
               !number(f[3],2,data.log) || !number(f[4],2,data.view)) return false;
            header=false;
        }else if(f[0]=="H"){
            Profile p;int favorite;
            if(count==11){
                int guard;
                if(!decodeNote(f[8],p.note) || !number(f[9],1,guard) || !parseRecent(f[10],p)) return false;
                p.guard=guard!=0;
            }else if(count!=8) return false;
            if(shortcuts || data.hosts.size()>=4096 || !wideText(f[1],p.name) || !wideText(f[2],p.address) ||
               !wideText(f[3],p.group) || !number(f[4],5,p.color) || !number(f[5],1,favorite) ||
               !number(f[6],homeEnv,p.environment) || !wideText(f[7],p.tags) || !hostOK(p,seen)) return false;
            p.favorite=favorite!=0;
            data.hosts.push_back(std::move(p));
        }else if(f[0]=="K"){
            if(count!=3 || ++shortcuts>64 || !portable_keys::overrideOne(data.shortcuts,f[1],f[2])) return false;
        }else return false;
    }
    return portable_keys::validMap(data.shortcuts);
}
bool encode(const Data& data,std::string& result){
    if(data.hosts.size()>4096 || unsigned(data.wide)>1 || unsigned(data.left)>1 ||
       unsigned(data.log)>2 || unsigned(data.view)>2) return false;
    std::string out="VPD1";
    for(int v:{data.wide,data.left,data.log,data.view}) out+='\t'+std::to_string(v);
    out+='\n';
    std::set<Str> seen;
    for(const auto& p:data.hosts){
        if(p.auth || !p.key.empty() || !p.consent.empty() || !hostOK(p,seen)) return false;
        Str row=L"H\t"+p.name+L"\t"+p.address+L"\t"+p.group+L"\t"+std::to_wstring(p.color)+
                (p.favorite?L"\t1\t":L"\t0\t")+std::to_wstring(p.environment)+L"\t"+p.tags;
        char bytes[4096];
        int n=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,row.data(),int(row.size()),bytes,sizeof(bytes),nullptr,nullptr);
        if(!n || out.size()+n>limit) return false;
        out.append(bytes,n);
        if(p.extended()){
            out+='\t';
            if(!p.note.empty()){
                n=WideCharToMultiByte(CP_UTF8,WC_ERR_INVALID_CHARS,p.note.data(),int(p.note.size()),bytes,sizeof(bytes),nullptr,nullptr);
                if(!n) return false;
                for(int i=0;i<n;++i){
                    unsigned char b=bytes[i];out+=hex[b>>4];out+=hex[b&15];
                }
            }
            out+=p.guard?"\t1\t":"\t0\t";
            out+=std::to_string(p.recent);
        }
        out+='\n';
    }
    if(!portable_keys::append(data.shortcuts,out) || out.size()>limit) return false;
    result=std::move(out);return true;
}
bool save(const Data& data){
    std::string bytes;
    return encode(data,bytes) && portable::persist(bytes);
}
bool sameHost(const Profile& a,const Profile& b){
    return route(a)==route(b) && a.group==b.group && a.color==b.color && a.favorite==b.favorite &&
           a.tags==b.tags && a.environment==b.environment && a.consent==b.consent &&
           a.note==b.note && a.guard==b.guard && a.recent==b.recent;
}
struct Choice {
    LPCWSTR name;
    int Data::*field;
    std::array<Part,3> values;
    bool set(Data& data,Part value) const {
        auto pos=std::find(values.begin(),values.end(),value);
        if(value.empty() || pos==values.end()) return false;
        data.*field=int(pos-values.begin());return true;
    }
};
constexpr Choice choices[]={
    {layoutFile,&Data::wide,{"inline\n","wide\n"}},
    {catalogFile,&Data::left,{"top\n","left\n"}},
    {L"log-highlight",&Data::log,{"0","A","B"}}
};
bool localAppearance(Data& data){
    for(auto& c:choices){
        std::string value(c.values[data.*c.field]);
        if(!localChoice(c.name,value) || !c.set(data,value)) return false;
    }
    return true;
}
bool choice(std::wstring_view name,std::string& value,bool write){
    Data data;
    if(!decode(portable::payload(),data)) return false;
    for(auto& c:choices) if(name==c.name){
        if(write) return c.set(data,value) && save(data);
        value=c.values[data.*c.field];return true;
    }
    return false;
}
} // namespace settings
