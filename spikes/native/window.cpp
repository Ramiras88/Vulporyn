#define UNICODE
#include <windows.h>
#include <d2d1.h>
#include <dwrite.h>
#include <wrl/client.h>
#include <cstdio>
using Microsoft::WRL::ComPtr;
extern "C" void input(void*);
extern "C" const wchar_t* frame(void*,bool*);
static void* data;
static bool cpu;
static ComPtr<ID2D1Factory> factory;
static ComPtr<IDWriteFactory> writeFactory;
static ComPtr<IDWriteTextFormat> font;
static ComPtr<ID2D1HwndRenderTarget> canvas;
static ComPtr<ID2D1SolidColorBrush> brush;
static void check(HRESULT hr){if(FAILED(hr)){fprintf(stderr,"HRESULT %08lx\n",(unsigned long)hr);ExitProcess(3);}}
static LRESULT CALLBACK proc(HWND h,UINT m,WPARAM w,LPARAM l){
    switch(m){
    case WM_KEYDOWN: if(w==VK_ESCAPE){DestroyWindow(h);return 0;} input(data);InvalidateRect(h,nullptr,FALSE);return 0;
    case WM_SIZE: if(canvas && w!=SIZE_MINIMIZED) check(canvas->Resize(D2D1::SizeU(LOWORD(l),HIWORD(l))));return 0;
    case WM_PAINT:{
        PAINTSTRUCT ps;BeginPaint(h,&ps);
        if(!canvas){RECT r;GetClientRect(h,&r);
            auto props=D2D1::RenderTargetProperties(cpu?D2D1_RENDER_TARGET_TYPE_SOFTWARE:D2D1_RENDER_TARGET_TYPE_DEFAULT);
            check(factory->CreateHwndRenderTarget(props,D2D1::HwndRenderTargetProperties(h,D2D1::SizeU(r.right,r.bottom)),&canvas));
            check(canvas->CreateSolidColorBrush(D2D1::ColorF(0x38dfa1),&brush));}
        bool next=false;auto text=frame(data,&next);auto size=canvas->GetSize();
        canvas->BeginDraw();canvas->Clear(D2D1::ColorF(0x141729));
        canvas->DrawText(text,(UINT32)wcslen(text),font.Get(),D2D1::RectF(16,12,size.width,size.height),brush.Get());
        auto hr=canvas->EndDraw();EndPaint(h,&ps);
        if(hr==D2DERR_RECREATE_TARGET){brush.Reset();canvas.Reset();next=true;}else check(hr);
        if(next)InvalidateRect(h,nullptr,FALSE);return 0;}
    case WM_DESTROY:PostQuitMessage(0);return 0;
    }return DefWindowProc(h,m,w,l);
}
extern "C" int run_window(void* s,bool software){
    data=s;cpu=software;SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2);
    check(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED,factory.GetAddressOf()));
    check(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED,__uuidof(IDWriteFactory),(IUnknown**)writeFactory.GetAddressOf()));
    check(writeFactory->CreateTextFormat(L"Consolas",nullptr,DWRITE_FONT_WEIGHT_NORMAL,DWRITE_FONT_STYLE_NORMAL,DWRITE_FONT_STRETCH_NORMAL,16,L"ru-ru",&font));
    check(font->SetLineSpacing(DWRITE_LINE_SPACING_METHOD_UNIFORM,20,16));
    WNDCLASS wc{};wc.hInstance=GetModuleHandle(nullptr);wc.lpfnWndProc=proc;wc.lpszClassName=L"VulporynNativeBench";wc.hCursor=LoadCursor(nullptr,IDC_ARROW);
    if(!RegisterClass(&wc))return 2;
    UINT dpi=GetDpiForSystem();RECT r={0,0,MulDiv(960,dpi,96),MulDiv(570,dpi,96)};AdjustWindowRectExForDpi(&r,WS_OVERLAPPEDWINDOW,FALSE,0,dpi);
    HWND h=CreateWindow(wc.lpszClassName,cpu?L"Vulporyn | DirectWrite CPU":L"Vulporyn | DirectWrite",WS_OVERLAPPEDWINDOW,CW_USEDEFAULT,CW_USEDEFAULT,r.right-r.left,r.bottom-r.top,nullptr,nullptr,wc.hInstance,nullptr);
    if(!h)return 4;ShowWindow(h,SW_SHOWNOACTIVATE);UpdateWindow(h);
    MSG msg{};while(GetMessage(&msg,nullptr,0,0)>0){TranslateMessage(&msg);DispatchMessage(&msg);}return 0;
}
