"""Local UI verification. New isolated data root for each run."""
import ctypes,os,subprocess,sys,time,tempfile,psutil
from pathlib import Path
import win32gui as g,win32process as wp,win32ui
from PIL import Image

def wait(fn,msg,sec=6):
    start=time.monotonic()
    while time.monotonic()-start<sec:
        x=fn()
        if x:return x
        time.sleep(.08)
    raise AssertionError(msg)

def windows(pid,cls):
    a=[]
    g.EnumWindows(lambda w,_:a.append(w) if wp.GetWindowThreadProcessId(w)[1]==pid and g.GetClassName(w)==cls and g.IsWindowVisible(w) else None,None)
    return a

def children(h):
    a=[]
    g.EnumChildWindows(h,lambda w,_:a.append(w) if g.IsWindowVisible(w) else None,None)
    return a

def capture(h,label):
    time.sleep(.35)
    _,_,w,d=g.GetClientRect(h);dc=g.GetDC(h);src=win32ui.CreateDCFromHandle(dc);dst=src.CreateCompatibleDC();bmp=win32ui.CreateBitmap();bmp.CreateCompatibleBitmap(src,w,d);dst.SelectObject(bmp)
    assert ctypes.windll.user32.PrintWindow(h,dst.GetSafeHdc(),3)
    im=Image.frombuffer('RGB',(w,d),bmp.GetBitmapBits(True),'raw','BGRX',0,1).copy()
    dst.DeleteDC();g.ReleaseDC(h,dc);g.DeleteObject(bmp.GetHandle());im.save('target/'+label+'.png');return im

class App:
    def __init__(self,exe,tmp):
        self.p=subprocess.Popen([exe,'--cmd'],env=dict(os.environ,VULPORYN_TEST_DIR=str(tmp)))
        self.h=wait(lambda:windows(self.p.pid,'VulporynWindow'),'terminal')[0]
    def manager(self,mode):
        g.PostMessage(self.h,273,301+mode,0)
        self.m=wait(lambda:windows(self.p.pid,'VulporynSSH'),'SSH window')[0]
        time.sleep(.2);return self.m
    def close(self):
        for h in windows(self.p.pid,'VulporynSSH'):g.PostMessage(h,16,0,0)
        if g.IsWindow(self.h):g.PostMessage(self.h,16,0,0)
        time.sleep(.4)
        for h in windows(self.p.pid,'#32770'):g.PostMessage(h,273,6,0)
        try:self.p.wait(4)
        except subprocess.TimeoutExpired:self.p.terminate()

def smoke(exe,tmp):
    a=App(exe,tmp)
    try:
        dims=[]
        for n in [-1,0,1,2]:
            h=a.manager(n);img=capture(h,'ssh-view'+str(n));dims.append(img.size)
            print('view',n,img.size,[(g.GetDlgCtrlID(w),g.GetClassName(w)) for w in children(h)][:18]);g.PostMessage(h,16,0,0);wait(lambda:not g.IsWindow(h),'dismiss')
        assert dims[0]==dims[1] and len(set(dims))==3
        assert not any(c.name().lower()=='ssh.exe' for c in psutil.Process(a.p.pid).children(recursive=True))
    finally:a.close()
if __name__=='__main__':
    with tempfile.TemporaryDirectory(dir='D:/AI/Hermes/cache/scratch') as t:smoke(str(Path(sys.argv[1]).resolve()),t)
