"""Check the outer frame, not just the rendered client area. Only touch our child."""
import ctypes, sys, time, subprocess
from pathlib import Path
import win32gui as g, win32process as wp
ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
exe=Path(sys.argv[1] if len(sys.argv)>1 else 'target/release/vulporyn.exe').resolve()
for args in ([],['--cmd']):
    p=subprocess.Popen([exe,*args]);h=None
    try:
        for _ in range(120):
            a=[]
            g.EnumWindows(lambda w,_: a.append(w) if wp.GetWindowThreadProcessId(w)[1]==p.pid and g.IsWindowVisible(w) and g.GetClassName(w)=='VulporynWindow' else None,None)
            if a:
                h=a[0];break
            time.sleep(.05)
        assert h
        def offset():
            l,t,r,b=g.GetWindowRect(h);x,y=g.ClientToScreen(h,(0,0));return (x-l,y-t)
        start=offset();time.sleep(.45);settled=offset()
        x,y,r,b=g.GetWindowRect(h);g.MoveWindow(h,x,y,r-x-32,b-y-32,True);time.sleep(.2);resized=offset()
        g.ShowWindow(h,3);time.sleep(.35);assert ctypes.windll.user32.IsZoomed(h)
        g.ShowWindow(h,9);time.sleep(.35);restored=offset()
        g.ShowWindow(h,6);time.sleep(.25);assert g.IsIconic(h)
        g.ShowWindow(h,9);time.sleep(.35);normal=offset()
        print(args or ['PowerShell'],'start, settled, resize, maximize/restore, minimize/restore:',start,settled,resized,restored,normal)
        assert start==settled==resized==restored==normal==(0,0),'unexpected system frame'
    finally:
        if h and g.IsWindow(h):g.PostMessage(h,16,0,0)
        try:p.wait(5)
        except subprocess.TimeoutExpired:p.terminate()
