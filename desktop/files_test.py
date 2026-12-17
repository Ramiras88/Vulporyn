"""Vulporyn files integration: isolated interactive SSH + second profile, no clipboard."""
from upload_test import UploadApp,wait,windows,children,g,wc,Path,sys,fixture,tree,capture,drop
from manual_ssh_test import text,connect,command
import time,os

def owned_windows(owner):
    found=[]
    g.EnumWindows(lambda w,_:found.append(w) if g.GetWindow(w,4)==owner else None,None)
    return found

def run(exe,a,b):
    src=a.root/'Папка тест';src.mkdir();(src/'empty').mkdir();(src/'.dot').write_bytes(b'')
    (src/'packet.bin').write_bytes(os.urandom(2**20+123));(src/'имя с пробелами').write_bytes(b'123')
    local=a.tmp/'local copy';local.mkdir()
    known=a.app/'known_hosts';known.write_bytes(known.read_bytes()+(b.app/'known_hosts').read_bytes())
    app=UploadApp(exe,a)
    try:
        child=connect(app,a,command(a,False))
        app.connect(b)
        g.PostMessage(app.h,260,49,1<<29|1);time.sleep(.35)
        g.PostMessage(app.h,wc.WM_COMMAND,213,0)
        h=wait(lambda:windows(app.p.pid,'VulporynFiles'),'No SFTP browser')[0]
        def ctl(i):return g.GetDlgItem(h,i)
        def press(i):g.PostMessage(ctl(i),wc.BM_CLICK,0,0)
        def count(i):return g.SendMessage(ctl(i),wc.LB_GETCOUNT if g.GetClassName(ctl(i)).lower()=='listbox' else 0x1004,0,0)
        def confirm_if_any():
            for box in windows(app.p.pid,'#32770'):
                if any(g.GetDlgCtrlID(w)==wc.IDYES for w in children(box)):g.PostMessage(box,wc.WM_COMMAND,wc.IDYES,0)
        def copied(folder):
            confirm_if_any()
            if not (folder/src.name/'имя с пробелами').is_file() or g.IsWindowEnabled(ctl(409)):return False
            return tree(folder/src.name)==tree(src)
        wait(lambda:count(402)>=2,'listing source',12);capture(h,'files-single')
        print('list',g.GetClassName(ctl(402)),text(h,401),count(402),flush=True)
        assert not b.lookups,'contacted other SFTP server without user request'
        g.SendMessage(ctl(401),12,0,'/Папка тест');g.PostMessage(ctl(401),256,wc.VK_RETURN,1)
        wait(lambda:count(402)==4 and not g.IsWindowEnabled(ctl(409)),'open subdirectory')
        capture(h,'files-subdir')
        probe=a.tmp/'review-only.txt';probe.write_text('review')
        drop(app.h,[probe])
        review=wait(lambda:windows(app.p.pid,'VulporynUpload'),'review after browser')[0]
        assert text(review,301)==text(h,401)=='/Папка тест','missing SFTP directory hint'
        g.PostMessage(review,16,0,0);wait(lambda:not g.IsWindow(review),'close review')
        assert not a.written and not b.written
        press(403);wait(lambda:count(402)==2 and text(h,401)=='/','back to parent')
        def select():
            c=ctl(402)
            if g.GetClassName(c).lower()=='listbox':
                g.SendMessage(c,wc.LB_SETSEL,1,-1);g.PostMessage(h,273,402|(wc.LBN_SELCHANGE<<16),c)
            else:
                g.PostMessage(c,256,wc.VK_END,1);time.sleep(.1)
                assert g.SendMessage(c,0x100C,-1,2)==1,'Unicode folder not selected'
            time.sleep(.25)
        select();g.SendMessage(ctl(407),12,0,str(local));press(406)
        wait(lambda:copied(local),'downloaded tree mismatch',18);assert any(g.GetClassName(w)=='VulporynTransfers' for w in owned_windows(app.h)), 'download missing from center';print('PASS: recursive download bytes, hidden, Unicode, empty dirs')
        time.sleep(.5);press(405);wait(lambda:g.IsWindowVisible(ctl(425)),'second pane')
        combo=ctl(425);index=0;assert g.SendMessage(combo,wc.CB_GETCOUNT,0,0)==2  # peer, same SSH
        g.SendMessage(combo,wc.CB_SETCURSEL,index,0);g.PostMessage(h,273,425|(wc.CBN_SELCHANGE<<16),combo)
        wait(lambda:count(422)>=1,'right list',12);capture(h,'files-twin');select();press(410)
        ask=wait(lambda:windows(app.p.pid,'#32770'),'copy confirmation')[0]
        assert not b.written
        g.PostMessage(ask,273,wc.IDNO,0);wait(lambda:not g.IsWindow(ask),'decline transfer')
        assert not b.written and not (b.root/src.name).exists()
        print('PASS: subfolder hint; cancelled confirmation wrote nothing')
        press(410)
        wait(lambda:copied(b.root),'relay tree mismatch',18);print('PASS: server to server identical tree')
        time.sleep(.4);g.PostMessage(h,16,0,0);wait(lambda:not g.IsWindow(h),'close files');assert child.is_running() and b.ready.is_set()
    finally:
        app.close()
        app.p.wait(5)
        wait(lambda:not a.ready.is_set() and not b.ready.is_set(),'fixture SSH clients still attached')
if __name__=='__main__':
    with fixture() as a,fixture() as b:run(Path(sys.argv[1]).resolve(strict=True),a,b)
