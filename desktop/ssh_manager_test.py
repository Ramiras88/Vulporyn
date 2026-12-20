"""Local UI verification. New isolated data root for each run."""
import ctypes,os,subprocess,sys,time,tempfile,psutil
from pathlib import Path
import win32gui as g,win32process as wp,win32ui,win32con as wc
ERROR_NO_MORE_FILES = 18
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
    # Before the first HWND on a private desktop, EnumWindows can return ERROR_NO_MORE_FILES.
    def collect(w,_):
        if wp.GetWindowThreadProcessId(w)[1]==pid and g.GetClassName(w)==cls and g.IsWindowVisible(w):
            a.append(w)
        return True
    # An empty private desktop can leave LastError untouched. pywin32 reads
    # that slot on a zero result; never misreport a previous call's error.
    ctypes.windll.kernel32.SetLastError(0)
    try:
        g.EnumWindows(collect,None)
    except g.error as e:
        if e.args[:2]!=(ERROR_NO_MORE_FILES, 'EnumWindows') or a:
            raise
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


def check_editor(h, wide=False, editing=False):
    def bounds(i):
        c=g.GetDlgItem(h,i)
        assert g.IsWindowVisible(c), i
        l,t,r,b=g.GetWindowRect(c)
        return (*g.ScreenToClient(h,(l,t)), *g.ScreenToClient(h,(r,b)))

    _,_,w,d=g.GetClientRect(h)
    assert g.ClientToScreen(h,(0,0)) == g.GetWindowRect(h)[:2], 'system strip'
    favorite,save,cancel=map(bounds,(207,208,209))
    assert cancel[1::2] == save[1::2] and cancel[2] < save[0]
    if wide:
        swatch=bounds(225)
        assert swatch[2] < favorite[0] and abs(sum(swatch[1::2])-sum(favorite[1::2])) <= 2
        assert cancel[2]-cancel[0] == save[2]-save[0] and cancel[0] < w*.05
        assert w-save[2] < w*.05 and save[0]-cancel[2] < w*.04
    else:
        assert favorite[1::2] == cancel[1::2] and favorite[2] < cancel[0], ('inline',favorite,cancel,save)
    assert bounds(225)[3] < cancel[1] and save[2] < w and save[3] < d
    assert d < w * .8, ('not compact',w,d)
    fields=list(map(bounds,(201,202,203,204)))
    assert all(a[3] < b[1] for a,b in zip(fields,fields[1:]))
    if g.IsWindowVisible(g.GetDlgItem(h,205)):
        key,browse=map(bounds,(205,206))
        assert fields[-1][3] < key[1] and key[2] < browse[0] and browse[3] < bounds(220)[1]
        retry=bounds(211)
        assert max(key[3],browse[3]) < retry[1] and retry[3] < bounds(220)[1]
        assert 0 < retry[0] < retry[2] < w and g.SendMessage(g.GetDlgItem(h,211),wc.BM_GETCHECK)==0
    else:
        assert not g.IsWindowVisible(g.GetDlgItem(h,206))
        assert not g.IsWindowVisible(g.GetDlgItem(h,211))
    if editing:
        remove=bounds(210)
        assert remove[3] < fields[0][1] and remove[2] < bounds(103)[0]
    return w,d


def set_auth(h,method):
    auth=g.GetDlgItem(h,204)
    g.SendMessage(auth,wc.CB_SETCURSEL,method,0)
    g.SendMessage(h,wc.WM_COMMAND,(wc.CBN_SELCHANGE<<16)|204,auth)


def editors(exe,tmp):
    a=App(exe,tmp)
    try:
        for mode in (0,1,2):
            h=a.manager(mode)
            before=g.GetClientRect(h)
            g.SendMessage(g.GetDlgItem(h,102),wc.BM_CLICK,0,0)
            short=check_editor(h)
            set_auth(h,2)
            size=check_editor(h)
            assert size[1]>short[1] and g.IsWindowVisible(g.GetDlgItem(h,205))
            if mode==0:capture(h,'ssh-editor-key')
            g.SendMessage(g.GetDlgItem(h,208),wc.BM_CLICK,0,0)
            check_editor(h)  # invalid input keeps the form and actions available
            g.PostMessage(g.GetDlgItem(h,205),wc.WM_KEYDOWN,wc.VK_ESCAPE,1)
            wait(lambda:g.GetClientRect(h)==before,'restore manager after validation')
            print('inline',mode,short,'key',size,'Escape OK')
        assert not (Path(tmp)/'ssh-profiles.v1').exists()
        assert not (Path(tmp)/'ssh-editor-layout').exists()
    finally:a.close()


def layout_preferences(exe,tmp):
    pref=Path(tmp)/'ssh-editor-layout'
    book=Path(tmp)/'ssh-profiles.v1'
    def click(i):
        g.SendMessage(g.GetDlgItem(h,i),wc.BM_CLICK,0,0)
    def edit():
        g.PostMessage(g.GetDlgItem(h,101),wc.WM_KEYDOWN,wc.VK_F2,1)
        wait(lambda:any(g.GetDlgCtrlID(c)==210 for c in children(h)),'F2 edit')
    def choose(wide):
        snapshot=book.read_bytes()
        previous=pref.stat() if pref.exists() else None
        g.SendMessage(a.h,wc.WM_COMMAND,50011 if wide else 50010,0)
        assert pref.is_file(), 'missing ssh-editor-layout'
        assert pref.read_bytes() == (b'wide\n' if wide else b'inline\n')
        if previous:assert not os.path.samestat(previous,pref.stat()), 'preference overwritten in place'
        assert not list(Path(tmp).glob('ssh-editor-layout*.tmp'))
        assert book.read_bytes()==snapshot, 'layout changed profiles or preferred view'

    a=App(exe,tmp)
    try:
        h=a.manager(1)
        drawer=g.GetClientRect(h)
        dpi=ctypes.windll.user32.GetDpiForWindow(a.h)
        assert abs(g.GetWindowRect(h)[1]-g.GetWindowRect(a.h)[1]-30*dpi/96)<=1, 'drawer offset'
        click(113)  # explicitly prefer the drawer
        click(102)
        for i,value in ((201,'Сборка'),(202,'lab@127.0.0.1:22102'),(203,'Работа')):
            g.SendMessage(g.GetDlgItem(h,i),wc.WM_SETTEXT,0,value)
        click(223)
        click(207)
        click(208)
        assert book.read_bytes().decode('utf-16le').startswith('VSH1\x01\x00\x03\x01')
        choose(True)
    finally:a.close()

    a=App(exe,tmp)
    try:
        assert g.GetClientRect(a.manager(-1))==drawer
        for mode in (0,1,2):
            h=a.manager(mode)
            before=g.GetClientRect(h)
            click(102)
            short=check_editor(h,wide=True)
            set_auth(h,2)
            expanded=check_editor(h,wide=True)
            assert expanded[1] > short[1]
            if mode==0:capture(h,'ssh-editor-wide-key')
            set_auth(h,1)
            assert check_editor(h,wide=True)==short
            click(209)
            assert g.GetClientRect(h)==before
            edit()
            size=check_editor(h,wide=True,editing=True)
            if mode==0:
                capture(h,'ssh-editor-wide')
                g.SendMessage(g.GetDlgItem(h,201),wc.WM_SETTEXT,0,'Сборка 2')
                click(208)
                assert 'Сборка 2' in book.read_bytes().decode('utf-16le')
            else:
                click(209)
            assert g.GetClientRect(h)==before
            print('wide',mode,size,'key',expanded,'new, F2, return OK')
        edit()
        g.SendMessage(g.GetDlgItem(h,201),wc.WM_SETTEXT,0,'Черновик')
        choose(False)
        check_editor(h,editing=True)
        draft=ctypes.create_unicode_buffer(97)
        g.SendMessage(g.GetDlgItem(h,201),wc.WM_GETTEXT,len(draft),ctypes.addressof(draft))
        assert draft.value=='Черновик', 'layout lost unsaved input'
        capture(h,'ssh-editor-inline')
        click(209)
        assert 'Черновик' not in book.read_bytes().decode('utf-16le')
    finally:a.close()

    a=App(exe,tmp)
    try:
        h=a.manager(-1)
        assert g.GetClientRect(h)==drawer
        edit()
        check_editor(h,editing=True)
        for answer in (wc.IDNO,wc.IDYES):
            g.PostMessage(g.GetDlgItem(h,210),wc.BM_CLICK,0,0)
            dialog=wait(lambda:windows(a.p.pid,'#32770'),'delete confirmation')[0]
            assert g.GetWindow(dialog,wc.GW_OWNER)==h
            assert 'Сборка 2' in book.read_bytes().decode('utf-16le')
            g.PostMessage(dialog,wc.WM_COMMAND,answer,0)
            wait(lambda:not g.IsWindow(dialog),'closed confirmation')
        wait(lambda:book.read_bytes().decode('utf-16le')=='VSH1\x01','confirmed removal')
        choose(True)
        pref.write_bytes(b'wide\njunk')
        click(102)
        check_editor(h)
        click(209)
        assert pref.read_bytes()==b'wide\njunk', 'invalid preference changed without user action'
        assert not any(c.name().lower()=='ssh.exe' for c in psutil.Process(a.p.pid).children(recursive=True))
        print('restart, draft, preference isolation, delete No/Yes OK')
    finally:a.close()


def catalog(exe,tmp):
    root=Path(tmp)
    store=root/'ssh-profiles.v1'
    pref=root/'ssh-catalog-layout'
    def field(s):return chr(len(s))+s
    legacy='VSH1\1'+''.join('\0\3\1'+''.join(map(field,(f'web-{i:03}',f'ops@node{i}.example','Студия',''))) for i in range(500))
    store.write_bytes(legacy.encode('utf-16le'))
    def ctl(i):return g.GetDlgItem(h,i)
    def send(i,msg,w=0,l=0):return g.SendMessage(ctl(i),msg,w,l)
    def click(i):send(i,wc.BM_CLICK)
    def select(i,n):
        assert send(i,wc.CB_SETCURSEL,n)==n
        g.SendMessage(h,wc.WM_COMMAND,i|(wc.CBN_SELCHANGE<<16),ctl(i))
    def rect(i):return g.GetWindowRect(ctl(i))
    def count():return send(104,wc.LB_GETCOUNT)
    def size(width,height=760):
        g.ShowWindow(a.h,wc.SW_RESTORE)
        dpi=ctypes.windll.user32.GetDpiForWindow(a.h)
        g.SetWindowPos(a.h,0,0,0,round(width*dpi/96),round(height*dpi/96),wc.SWP_NOZORDER|wc.SWP_NOACTIVATE)
    def side():return rect(109)[2]<=rect(104)[0]
    def top():return rect(109)[3]<=rect(104)[1]
    a=App(exe,tmp)
    try:
        size(1100);h=a.manager(2)
        assert count()==500 and top() and not pref.exists()
        for i in range(2):
            send(104,wc.LB_SETCURSEL,i);click(106)
            ids={g.GetDlgCtrlID(w) for w in children(h)}
            assert {212,213}<=ids,'missing tags and environment in the profile editor'
            check_editor(h,editing=True)
            select(213,1)
            if i==0:
                send(212,wc.WM_SETTEXT,0,'x'*33);click(208)
                assert store.read_bytes()==legacy.encode('utf-16le') and g.IsWindowVisible(ctl(212))
            send(212,wc.WM_SETTEXT,0,'#nginx, Релиз, NGINX');click(208)
            assert count()==500 and send(104,wc.LB_GETCURSEL)==i
        snapshot=store.read_bytes();assert snapshot.decode('utf-16le').startswith('VSH3\1')
        send(101,wc.WM_SETTEXT,0,'web #NGINX #релиз');assert count()==2
        select(109,1);select(116,1);select(117,1);click(108);assert count()==2
        send(104,wc.LB_SETCURSEL,1);g.SendMessage(h,wc.WM_COMMAND,104|(wc.LBN_SELCHANGE<<16),ctl(104))
        capture(h,'catalog-a');click(119)
        assert side() and pref.read_bytes()==b'left\n' and send(104,wc.LB_GETCURSEL)==1
        assert count()==2 and send(109,wc.CB_GETCURSEL)==1 and send(117,wc.CB_GETCURSEL)==1
        capture(h,'catalog-b');click(122);assert count()==0
        click(121);assert count()==2
        click(118);assert count()==0;click(118);assert count()==2
        send(104,wc.LB_SETCURSEL,1);size(680);wait(top,'narrow fallback')
        assert pref.read_bytes()==b'left\n' and send(104,wc.LB_GETCURSEL)==1
        capture(h,'catalog-narrow');size(1100,480);wait(side,'restore left filters')
        assert rect(118)[3]<=rect(104)[3], 'left filter overlaps the selected server summary'
        capture(h,'catalog-short')
        click(119);assert top() and send(116,wc.CB_GETCURSEL)==1 and send(104,wc.LB_GETCURSEL)==1
        click(119);assert store.read_bytes()==snapshot
        send(101,wc.WM_SETTEXT,0,'ops@node4.example');assert count()==0,'quick entry bypassed filter'
        send(101,wc.WM_SETTEXT,0,'ops@node');assert count()==0,'explicit host selected a longer address under filters'
        send(101,wc.WM_SETTEXT,0,'ops@node1.example');assert count()==1
        send(101,wc.WM_SETTEXT,0,'ops@NODE1.example:22');assert count()==1
        send(101,wc.WM_SETTEXT,0,'OPS@node1.example');assert count()==0
        send(101,wc.WM_SETTEXT,0,'ops@node1.example:2222');assert count()==0
        print('PASS filtered route: exact host, case-sensitive login, default and alternate port')
        click(107);assert count()==500
        send(101,wc.WM_SETTEXT,0,'#ngin');assert count()==0
        assert not any(c.name().lower()=='ssh.exe' for c in psutil.Process(a.p.pid).children(recursive=True))
        print('PASS 500 legacy profiles, validation, exact multi-tag AND, filters, A/B selection, resize, no SSH')
    finally:a.close()
    a=App(exe,tmp)
    try:
        size(1100);h=a.manager(-1);assert g.GetClientRect(h)[2]<500,'drawer preference lost'
        click(112);assert side();send(101,wc.WM_SETTEXT,0,'#релиз #nginx node1.example');assert count()==1
        click(106);assert send(213,wc.CB_GETCURSEL)==1
        assert send(212,wc.WM_GETTEXTLENGTH)==len('nginx релиз')
        capture(h,'catalog-editor')
        click(208);assert store.read_bytes()==snapshot
        print('PASS restart, tagged round trip, independent SSH view and filter layout')
    finally:a.close()


def notes(exe,tmp):
    """Private desktop only. Seed confirmed times; never start an SSH client."""
    store=Path(tmp)/'ssh-profiles.v1'
    def field(s):return chr(len(s.encode('utf-16le'))//2)+s
    def profile(i):
        return ('\0\3\1'+''.join(map(field,(f'node-{i}',f'ops@node{i}.invalid','Lab','','')))
                +chr(4 if i==0 else 1)+field('web')+field(f'Note {i}')+'\0'+field(str(i)))
    initial=('VSH4\2'+''.join(profile(i) for i in range(40))).encode('utf-16le')
    store.write_bytes(initial)
    a=App(exe,tmp)
    def ctl(i):return g.GetDlgItem(h,i)
    def send(i,msg,w=0,l=0):return g.SendMessage(ctl(i),msg,w,l)
    def click(i):send(i,wc.BM_CLICK)
    def select(i,n):
        assert send(i,wc.CB_SETCURSEL,n)==n
        g.SendMessage(h,wc.WM_COMMAND,i|(wc.CBN_SELCHANGE<<16),ctl(i))
    def text(i):
        out=ctypes.create_unicode_buffer(1100)
        send(i,wc.WM_GETTEXT,len(out),ctypes.addressof(out));return out.value
    def select_row(n):
        assert send(104,wc.LB_SETCURSEL,n)==n
        g.SendMessage(h,wc.WM_COMMAND,104|(wc.LBN_SELCHANGE<<16),ctl(104))
    def size(width):
        dpi=ctypes.windll.user32.GetDpiForWindow(a.h)
        g.ShowWindow(a.h,wc.SW_RESTORE)
        g.SetWindowPos(a.h,0,0,0,round(width*dpi/96),round(720*dpi/96),wc.SWP_NOZORDER|wc.SWP_NOACTIVATE)
    def below():return g.GetWindowRect(ctl(133))[1]>=g.GetWindowRect(ctl(104))[3]
    def state():
        return (ctl(104),send(104,wc.LB_GETCURSEL),send(104,wc.LB_GETTOPINDEX),text(101),text(133),
                [send(i,wc.CB_GETCURSEL) for i in (109,116,117)],send(104,wc.LB_GETCOUNT))
    try:
        size(1100);h=a.manager(2)
        assert below() and text(133)=='Note 0' and not g.IsWindowVisible(ctl(131))
        select(116,5);assert send(104,wc.LB_GETCOUNT)==1;click(107)
        click(130);assert send(104,wc.LB_GETCOUNT)==39 and text(133)=='Note 39'
        select(109,1);select(116,1);select(117,1);click(108);send(101,wc.WM_SETTEXT,0,'node #web')
        select_row(12);send(104,wc.LB_SETTOPINDEX,10)
        before=state();assert before[4]=='Note 27' and before[-1]==39
        capture(h,'notes-compact')
        click(132);assert state()==before and g.GetWindowRect(ctl(133))[0]>=g.GetWindowRect(ctl(104))[2]
        capture(h,'notes-detail')
        size(680);wait(below,'narrow note');assert state()==before
        click(132);assert state()==before and store.read_bytes()==initial
        g.PostMessage(ctl(101),wc.WM_KEYDOWN,wc.VK_F2,1)
        wait(lambda:any(g.GetDlgCtrlID(c)==214 for c in children(h)),'note editor')
        assert text(214)=='Note 27' and g.IsWindowVisible(ctl(215)) and not send(215,wc.BM_GETCHECK)
        capture(h,'notes-editor')
        g.PostMessage(ctl(214),wc.WM_KEYDOWN,wc.VK_RETURN,1)
        wait(lambda:'\r\n' in text(214),'Enter inserts line break')
        for bad in ('x'*513,'bad\u202e'):
            send(214,wc.WM_SETTEXT,0,bad);click(208);assert store.read_bytes()==initial
        value='  & echo $HOME\r\n🌍  '
        send(214,wc.WM_SETTEXT,0,value);click(215);click(208)
        assert text(133)==value and value.replace('\r','') in store.read_bytes().decode('utf-16le')
        after=state();assert after[1:4]==before[1:4] and after[5:]==before[5:]
        click(106);assert send(215,wc.BM_GETCHECK) and text(214)==value
        select(213,4);assert not g.IsWindowVisible(ctl(215))
        select(213,1);assert not send(215,wc.BM_GETCHECK)
        send(214,wc.WM_SETTEXT,0,'');click(208)
        assert value.replace('\r','') not in store.read_bytes().decode('utf-16le')
        click(107);click(130);click(131);assert send(104,wc.LB_GETCOUNT)==0
        click(107);assert send(104,wc.LB_GETCOUNT)==40
        assert not any(c.name().lower()=='ssh.exe' for c in psutil.Process(a.p.pid).children(recursive=True))
        print('PASS notes, HOME, guard reset, recent order and clear, compact/details state and narrow layout')
    finally:a.close()


if __name__=='__main__':
    ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    with tempfile.TemporaryDirectory(dir='D:/AI/Hermes/cache/scratch') as t:
        exe=str(Path(sys.argv[1]).resolve())
        if sys.argv[2:]==['catalog']:
            catalog(exe,t)
        elif sys.argv[2:]==['notes']:
            notes(exe,t)
        else:
            smoke(exe,t)
            editors(exe,t)
            layout_preferences(exe,t)
