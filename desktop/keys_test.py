"""Send key messages only to an isolated Vulporyn instance. Windows, 100% DPI."""
from ssh_manager_test import App,windows,wait,capture,g,time,Path,tempfile,sys
from PIL import ImageChops

def alt(h,k):
    g.PostMessage(h,260,k,1<<29|1);time.sleep(.12)
def press(h,k):
    g.PostMessage(h,256,k,1);time.sleep(.1)
def act(h,k):
    g.PostMessage(h,273,k,0);time.sleep(.45)
def enter(h,text):
    for c in 'echo '+text+'\r':g.PostMessage(h,258,ord(c),0)
    time.sleep(.2)
def shot(h):return capture(h,'keys-current')
def same(a,b,r):return not ImageChops.difference(a.crop(r),b.crop(r)).getbbox()
def settings(a):
    act(a.h,310);return wait(lambda:windows(a.p.pid,'VulporynKeys'),'settings',2)[0]
exe=str(Path(sys.argv[1]).resolve())
with tempfile.TemporaryDirectory(dir='D:/AI/Hermes/cache/scratch') as tmp:
    a=App(exe,tmp);h=a.h
    try:
        time.sleep(.55);enter(h,'FIRST');first=shot(h);act(h,201);enter(h,'SECOND');second=shot(h);r=(14,38,800,230)
        assert not same(first,second,r)
        alt(h,49);assert same(first,shot(h),r),'Alt+1'
        alt(h,57);assert same(first,shot(h),r),'nonexistent tab'
        alt(h,50);assert same(second,shot(h),r),'Alt+2'
        print('tab switching and no digit leakage OK')
        act(h,202)
        for k,r1,r2 in [(37,(15,38,455,284),(550,38,970,284)),(39,(550,38,970,284),(15,38,455,284)),(38,(15,38,950,274),(15,356,950,590)),(40,(15,356,950,590),(15,38,950,274))]:
            if k==38:act(h,203)
            alt(h,k);alt(h,k);before=shot(h);enter(h,str(k));after=shot(h)
            assert not same(before,after,r1) and same(before,after,r2),k
        print('directional focus, idempotence and input isolation OK')
        w=settings(a);capture(w,'keys-settings');press(w,13);alt(w,50);press(w,27)
        assert g.IsWindow(w),'duplicate binding did not stay in capture mode'
        press(w,13);alt(w,ord('L'));press(w,27)
        wait(lambda:not g.IsWindow(w),'settings close')
    finally:a.close()
    a=App(exe,tmp);h=a.h
    try:
        time.sleep(.55);act(h,202);alt(h,ord('L'));before=shot(h);enter(h,'REBOUND');after=shot(h)
        assert not same(before,after,(15,38,455,284)) and same(before,after,(550,38,970,284))
        w=settings(a);press(w,46);press(w,27)
        act(h,204);alt(h,ord('L'));before=shot(h);enter(h,'CLEARED');after=shot(h)
        assert same(before,after,(15,38,455,284)) and not same(before,after,(550,38,970,284))
        w=settings(a);press(w,8);press(w,27);alt(h,37);before=shot(h);enter(h,'RESTORED');after=shot(h)
        assert not same(before,after,(15,38,455,284)) and same(before,after,(550,38,970,284))
        print('persistent remap, duplicate protection, clear and restore OK')
        act(h,205);shots=[]
        for i in range(1,10):
            if i>1:act(h,201)
            enter(h,'TAB_'+str(i));shots.append(shot(h))
        assert len({im.crop(r).tobytes() for im in shots})==9
        for i in [3,9,1,7,2,8,4,6,5]:
            alt(h,48+i);assert same(shots[i-1],shot(h),r),i
        print('all nine tabs incl overflow OK')
    finally:a.close()
