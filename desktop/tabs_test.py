"""Vulporyn Windows 100% DPI. Drive only the new process by window messages."""
import ctypes, sys, time, subprocess, psutil
from pathlib import Path
import win32gui as g, win32process as wp, win32ui
from PIL import Image,ImageChops
exe=Path(sys.argv[1]).resolve();p=subprocess.Popen([exe,'--cmd']);app=psutil.Process(p.pid)
def wins(cls):
    found=[]
    g.EnumWindows(lambda w,_:found.append(w) if wp.GetWindowThreadProcessId(w)[1]==p.pid and g.GetClassName(w)==cls else None,None)
    return found
def until(fn,desc):
    for _ in range(60):
        if fn():return
        time.sleep(.06)
    raise AssertionError(desc)
def shells():return [c for c in app.children(recursive=True) if c.name().lower()=='cmd.exe']
def mouse(msg,x,y):g.PostMessage(h,msg,int(msg in [513,512]),x+(y<<16))
def click(x,y):mouse(513,x,y);mouse(514,x,y);time.sleep(.12)
def act(n):g.PostMessage(h,273,n,0);time.sleep(.35)
def enter(s):
    for c in s+'\r':g.PostMessage(h,258,ord(c),0)
    time.sleep(.25)
def snap():
    if g.IsIconic(h):g.ShowWindow(h,9);time.sleep(.35)
    _,_,w,d=g.GetClientRect(h);dc=g.GetDC(h);src=win32ui.CreateDCFromHandle(dc);dst=src.CreateCompatibleDC();bmp=win32ui.CreateBitmap();bmp.CreateCompatibleBitmap(src,w,d);dst.SelectObject(bmp)
    assert ctypes.windll.user32.PrintWindow(h,dst.GetSafeHdc(),3)
    im=Image.frombuffer('RGB',(w,d),bmp.GetBitmapBits(True),'raw','BGRX',0,1).copy()
    dst.DeleteDC();g.ReleaseDC(h,dc);g.DeleteObject(bmp.GetHandle());return im
def changed(a,b,region):return ImageChops.difference(a.crop(region),b.crop(region)).getbbox() is not None
try:
    until(lambda:wins('VulporynWindow') and shells(),'initial session');h=wins('VulporynWindow')[0];time.sleep(.6)
    enter('cd /d %SystemRoot%');enter('cls');enter('echo ORIGINAL');base=snap()
    mouse(515,101,15);mouse(514,101,15)
    edit=lambda:g.FindWindowEx(h,0,'Edit',None)
    until(edit,'double click must open rename field');g.SendMessage(edit(),12,0,'Сборка');g.PostMessage(edit(),256,13,0);until(lambda:not edit(),'rename commit');time.sleep(.2)
    assert changed(base,snap(),(86,5,170,25));print('rename OK')
    mouse(517,100,15);until(lambda:wins('#32768'),'context menu')
    menu=g.SendMessage(wins('#32768')[0],0x01E1,0,0)
    assert {200,201,202,203,206} <= {g.GetMenuItemID(menu,i) for i in range(g.GetMenuItemCount(menu))}
    g.PostMessage(h,31,0,0);until(lambda:not wins('#32768'),'dismiss menu')
    act(201);until(lambda:len(shells())==2,'duplicate');time.sleep(.5);enter('cls');enter('echo ORIGINAL');assert not changed(base,snap(),(10,38,800,78)),'different working directory'
    enter('echo SECOND');mouse(513,258,15);mouse(512,96,15);mouse(514,96,15);time.sleep(.3);click(254,15)
    assert not changed(base,snap(),(10,38,800,143)),'tab order';mouse(520,96,15);until(lambda:len(shells())==1,'middle click');print('duplicate, reorder, middle OK')
    act(202);until(lambda:len(shells())==2,'split');time.sleep(.5);enter('cls');enter('echo RIGHT');snap().save('split-right.png');act(204)
    # Compare before/after typing, not before/after the cursor switches sides.
    a=snap();enter('echo LEFT');b=snap();assert changed(a,b,(16,38,465,280)) and not changed(a,b,(550,38,1000,280)),'input isolation'
    mouse(513,512,195);mouse(512,610,195);mouse(514,610,195);time.sleep(.4);assert changed(b,snap(),(502,330,620,450)),'divider drag'
    act(203);assert len(shells())==2;time.sleep(.25);click(140,422);a=snap();enter('echo BOTTOM');b=snap();b.save('split-below.png');assert changed(a,b,(16,360,985,610)) and not changed(a,b,(16,38,985,260))
    act(205);until(lambda:len(shells())==1,'pane close');print('split, resize, focus, collapse OK')
    enter(r'%SystemRoot%\System32\timeout.exe /t 25 /nobreak')
    until(lambda:any(c.name().lower()=='timeout.exe' for c in app.children(recursive=True)),'running Windows command')
    mouse(520,98,15);until(lambda:wins('#32770'),'busy warning');g.PostMessage(wins('#32770')[0],273,7,0);time.sleep(.4);assert p.poll() is None;print('busy cancellation OK')
    mouse(520,98,15);until(lambda:wins('#32770'),'busy confirmation');g.PostMessage(wins('#32770')[0],273,6,0);assert p.wait(6)==0
finally:
    if p.poll() is None:
        for w in wins('#32770'):g.PostMessage(w,273,6,0)
        for w in wins('VulporynWindow'):g.PostMessage(w,16,0,0)
        time.sleep(.3)
        for w in wins('#32770'):g.PostMessage(w,273,6,0)
        try:p.wait(4)
        except subprocess.TimeoutExpired:p.terminate()
