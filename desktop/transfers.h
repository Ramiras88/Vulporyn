#pragma once
#include <windows.h>
#include <windowsx.h>
#include "../shared/queue.h"
#include <memory>
#include <algorithm>
#include <vector>
#include <string>
namespace transfers {
using S=std::wstring;
using N=unsigned long long;
using std::to_wstring;
struct Item : vulporyn::JobState {
    S name,route;
    HWND panel{};
    bool upload=false,asking=false;
    double rate()const{return rate_at(GetTickCount64());}
};
using Ticket=std::shared_ptr<Item>;
// Only the window thread owns the queue. Workers see just their atomic fields.
inline std::vector<Ticket> rows;
inline HWND hub{},owner{};
inline int offset=0,visible=0,active=0,pending=0;
inline bool folded=true;
inline HFONT font{};
inline int px(int n){return MulDiv(n,GetDpiForWindow(owner),96);}
inline S speed(double n){wchar_t buf[64];swprintf_s(buf,L"%.1f %ls/с",n>=1048576?n/1048576:n/1024,n>=1048576?L"МБ":L"КБ");return buf;}
inline void update(){
    if(!hub)return;
    auto counts=vulporyn::schedule(rows,GetTickCount64());
    active=counts.active;pending=counts.pending;
    auto caption=L"Передачи · "+to_wstring(active)+L" / "+to_wstring(pending);
    SetWindowTextW(hub,caption.c_str());
    RECT r{};GetClientRect(owner,&r);POINT p{r.right,r.bottom};ClientToScreen(owner,&p);
    visible=std::clamp((int(r.bottom)-px(106))/px(68),1,4);
    visible=std::min(visible,int(rows.size()));offset=std::clamp(offset,0,std::max(0,int(rows.size())-visible));
    int w=std::min<int>(r.right-px(16),px(folded?140:356)),h=px(folded?24:42+68*visible);
    if(!IsIconic(owner))SetWindowPos(hub,nullptr,p.x-w-px(8),p.y-h-px(8),w,h,SWP_NOACTIVATE|SWP_NOZORDER);
    InvalidateRect(hub,nullptr,FALSE);
}
inline void draw(HWND h){
    PAINTSTRUCT ps;auto out=BeginPaint(h,&ps);RECT r;GetClientRect(h,&r);int w=r.right;
    auto dc=CreateCompatibleDC(out);auto bm=CreateCompatibleBitmap(out,w,r.bottom);auto old=SelectObject(dc,bm);
    SelectObject(dc,font);SetBkMode(dc,TRANSPARENT);
    constexpr auto jade=RGB(107,213,181),ink=RGB(220,227,242),dim=RGB(163,180,201),line=RGB(47,61,81);
    auto box=[&](RECT a,COLORREF c){SetDCBrushColor(dc,c);FillRect(dc,&a,(HBRUSH)GetStockObject(DC_BRUSH));};
    auto label=[&](int x,int y,int end,const S& s,COLORREF c){RECT a{x,px(y),end,px(y+20)};SetTextColor(dc,c);DrawTextW(dc,s.c_str(),-1,&a,DT_SINGLELINE|DT_VCENTER|DT_END_ELLIPSIS|DT_NOPREFIX);};
    box(r,RGB(24,31,47));SetDCBrushColor(dc,line);FrameRect(dc,&r,(HBRUSH)GetStockObject(DC_BRUSH));
    auto summary=vulporyn::progress(rows,GetTickCount64());
    double rate=summary.rate;
    if(folded){
        double fraction=summary.fraction;
        S percent=summary.known?to_wstring(std::min(99,int(100*fraction)))+L"%":L"…";
        label(px(8),1,px(47),percent,jade);
        label(px(49),1,w-px(3),rate>0?speed(rate):S(L"Подготовка"),ink);
        box({0,r.bottom-px(2),w,r.bottom},line);
        box({0,r.bottom-px(2),int(w*fraction),r.bottom},jade);
    }else label(px(12),9,w-px(133),L"⇅  "+to_wstring(active)+L" + "+to_wstring(pending)+L"    "+(active?speed(rate):S(L"Передачи")),jade);
    if(!folded){
        if(int(rows.size())>visible)label(w-px(132),9,w-px(80),L"‹    ›",ink);
        label(w-px(78),9,w-px(3),active+pending?L"Свернуть":L"Закрыть",ink);
        for(int i=0;i<visible;i++){
            auto t=rows[offset+i];int y=40+68*i;N n=t->bytes,b=t->total;
            double ratio=t->result==0?1:b?std::min(1.,double(n)/b):0;
            S state=t->result==0?L"Готово":t->result==1?L"Отменено":t->result==2?L"Ошибка":t->result>=3?L"С пропусками":t->stop?L"Отмена…":!t->start?L"В очереди":t->asking?L"Конфликт имён":!n?L"Подготовка…":speed(t->rate());
            if(t->result<0 && !t->stop && !t->asking && n && b>=n && t->rate()>0)state+=L" · ~"+to_wstring(N((b-n)/t->rate()))+L" с";
            box({1,px(y),w-1,px(y)+1},line);
            label(px(12),y+3,w-px(86),t->name,ink);
            label(w-px(78),y+3,w-px(4),t->result<0?L"Отменить":L"Убрать",dim);
            box({px(12),px(y+26),w-px(12),px(y+29)},line);box({px(12),px(y+26),px(12)+int((w-px(24))*ratio),px(y+29)},jade);
            label(px(12),y+34,w-px(174),t->route,dim);label(w-px(169),y+34,w-px(4),state,t->result==2?RGB(249,157,161):jade);
        }
    }
    BitBlt(out,0,0,w,r.bottom,dc,0,0,SRCCOPY);SelectObject(dc,old);DeleteObject(bm);DeleteDC(dc);EndPaint(h,&ps);
}
inline void action(int id){
    if(id==501){
        if(!folded && !active && !pending){ShowWindow(hub,SW_HIDE);KillTimer(hub,1);return;}
        folded=!folded;
        if(folded)for(auto& t:rows)if(t->upload && !t->asking && t->result<0 && IsWindow(t->panel))ShowWindow(t->panel,SW_HIDE);
    }else if(id>=510 && id<510+visible){
        int i=offset+id-510;auto t=rows[i];
        if(t->result>=0)rows.erase(rows.begin()+i);
        else if(!t->stop.exchange(true) && IsWindow(t->panel))SendMessageW(t->panel,WM_COMMAND,t->upload?303:409,0);
    }
    update();if(rows.empty()){ShowWindow(hub,SW_HIDE);KillTimer(hub,1);}
}
inline void history(){
    if(!hub || rows.empty())return;
    if(IsWindowVisible(hub) && !folded){action(501);return;}
    folded=false;offset=int(rows.size());update();
    SetWindowPos(hub,HWND_TOP,0,0,0,0,SWP_SHOWWINDOW|SWP_NOACTIVATE|SWP_NOMOVE|SWP_NOSIZE);
}
inline LRESULT CALLBACK proc(HWND h,UINT m,WPARAM wp,LPARAM lp){
    switch(m){
    case WM_MOUSEACTIVATE:return MA_NOACTIVATE;
    case WM_ERASEBKGND:return 1;
    case WM_PAINT:draw(h);return 0;
    case WM_TIMER:update();return 0;
    case WM_CLOSE:if(!folded)action(501);return 0;
    case WM_COMMAND:action(LOWORD(wp));return 0;
    case WM_MOUSEWHEEL:offset+=GET_WHEEL_DELTA_WPARAM(wp)>0?-1:1;update();return 0;
    case WM_LBUTTONUP:{
        RECT r;GetClientRect(h,&r);int x=GET_X_LPARAM(lp),y=GET_Y_LPARAM(lp);
        if(folded || y<px(40)){
            if(!folded && int(rows.size())>visible && x>=r.right-px(145) && x<r.right-px(82)){offset+=x<r.right-px(115)?-1:1;update();}
            else action(501);
        }else{
            int i=(y-px(40))/px(68);if(i>=visible)return 0;
            auto t=rows[offset+i];
            if(x>=r.right-px(82) && y<px(40+68*i+25))action(510+i);
            else if(t->result<0 && t->upload && IsWindow(t->panel)){ShowWindow(t->panel,SW_SHOW);SetForegroundWindow(t->panel);}
        }return 0;}
    case WM_NCDESTROY:hub=nullptr;DeleteObject(font);font=nullptr;rows.clear();break;
    }
    return DefWindowProcW(h,m,wp,lp);
}
inline Ticket add(HWND parent,HWND panel,bool upload,S name,S route){
    if(!hub){
        owner=parent;WNDCLASSW c{};c.lpfnWndProc=proc;c.lpszClassName=L"VulporynTransfers";c.hInstance=GetModuleHandleW(nullptr);c.hCursor=LoadCursor(nullptr,IDC_ARROW);
        if(!RegisterClassW(&c) && GetLastError()!=ERROR_CLASS_ALREADY_EXISTS)return {};
        hub=CreateWindowExW(WS_EX_TOOLWINDOW|WS_EX_NOACTIVATE,c.lpszClassName,L"",WS_POPUP,0,0,1,1,parent,nullptr,c.hInstance,nullptr);
        if(!hub)return {};
        font=CreateFontW(-px(13),0,0,0,400,0,0,0,DEFAULT_CHARSET,0,0,CLEARTYPE_QUALITY,0,L"Segoe UI");
    }
    while(rows.size()>=vulporyn::history_limit){auto it=std::find_if(rows.begin(),rows.end(),[](auto& t){return t->result>=0;});if(it==rows.end())return {};rows.erase(it);}
    if(!SetTimer(hub,1,200,nullptr))return {};
    auto t=std::make_shared<Item>();t->panel=panel;t->upload=upload;t->route=std::move(route);t->name=name.substr(name.find_last_of(L"/\\")+1);
    rows.push_back(t);if(!IsWindowVisible(hub))folded=true;offset=int(rows.size());update();SetWindowPos(hub,HWND_TOP,0,0,0,0,SWP_SHOWWINDOW|SWP_NOACTIVATE|SWP_NOMOVE|SWP_NOSIZE);return t;
}
inline void finish(const Ticket& t,int result){
    if(!t)return;
    t->result=result;t->panel=nullptr;update();
    if(result>=2 && folded){folded=false;update();}
    if(!pending && !active){KillTimer(hub,1);if(folded)ShowWindow(hub,SW_HIDE);}
}
}
