"""Private desktop only. Diagnostic build substitutes clipboard calls in files_ui.cpp.
The baseline marker is the SHA256 of the known pre-fix EXE, which never reads
Windows clipboard for either action. Never run these actions on a shared clipboard.
"""
import hashlib, sys, os
from pathlib import Path
from panels_test import command, listing, navigate, text, FILES, PASTE, COPY
from workspaces_test import require_private
from upload_test import UploadApp, children, fixture, g, wait, wc, windows, UPLOAD, START, click


def run(exe,f):
    data=exe.read_bytes()
    diagnostic='VP42_TEST_HDROP'.encode('utf-16le') in data
    assert diagnostic or hashlib.sha256(data).hexdigest()=='22fa6ab3c4abf1ad51f8ae2785d43dc096b9ab449c3e54232fcb76a7f1e5ea35'
    src=f.tmp/'отчёт 45.txt'; src.write_bytes(bytes(range(256))*23)
    folder=f.tmp/'вложенные';folder.mkdir();(folder/'a.bin').write_bytes(b'folder-data')
    os.environ['VP42_TEST_HDROP']=str(src)+'|'+str(folder)
    (f.root/'keep.txt').write_bytes(b'original')
    app=UploadApp(exe,f,bundled=(exe.parent/'OpenSSH/ssh.exe').exists())
    def reviews():return windows(app.p.pid,UPLOAD)
    def boxes():return windows(app.p.pid,'#32770')
    try:
        app.connect(f);command(app.h,FILES)
        panel=wait(lambda:windows(app.p.pid,'VulporynFiles'),'browser')[0]
        listing(panel,'/',2);navigate(panel,'/target',0)
        def review(h,cmd):
            if cmd==PASTE:
                (f.app/'ctrl').touch()
                g.PostMessage(g.GetDlgItem(h,402),wc.WM_KEYDOWN,ord('V'),1)
            else:command(h,cmd)
            dlg=wait(lambda:reviews() or boxes(),'no upload review')[0]
            if g.GetClassName(dlg)=='#32770':
                words=' '.join(g.GetWindowText(w) for w in children(dlg))
                g.PostMessage(dlg,wc.WM_CLOSE,0,0);wait(lambda:not g.IsWindow(dlg),'dismiss')
                raise AssertionError('Expected upload review; got '+words[:125])
            wait(lambda:text(dlg,301)=='/target','wrong SFTP folder')
            assert str(f.port) in text(dlg,304) and not f.written
            return dlg
        dlg=review(app.h,217)
        g.PostMessage(dlg,wc.WM_CLOSE,0,0);wait(lambda:not reviews(),'decline')
        assert not f.written and not list(f.target.iterdir())
        print('PASS QuickPaste review, explicit cancel, zero writes')
        view=navigate(panel,'/',2)
        g.PostMessage(view,wc.WM_KEYDOWN,wc.VK_END,1)
        wait(lambda:g.SendMessage(view,0x100C,-1,2)==1,'select last row')
        g.SendMessage(panel,wc.WM_COMMAND,COPY,0)
        navigate(panel,'/target',0)
        command(panel,PASTE)
        dlg=wait(lambda:boxes() or reviews(),'missing SFTP choice')[0]
        assert {wc.IDYES,wc.IDNO}<={g.GetDlgCtrlID(w) for w in children(dlg)}
        command(dlg,wc.IDNO); wait(lambda:not g.IsWindow(dlg),'decline remote')
        (f.app/'sequence2').touch()
        for flag,phrase in [('busy','занят'),('invalid','Не удалось прочитать')]:
            path=f.app/flag;path.touch();command(panel,PASTE)
            dlg=wait(lambda:boxes() or reviews(),'missing rejection')[0]
            assert any(phrase in g.GetWindowText(w) for w in children(dlg)),flag
            g.PostMessage(dlg,wc.WM_CLOSE,0,0); wait(lambda:not g.IsWindow(dlg),'dismiss');path.unlink()
            assert not f.written
        print('PASS SFTP priority, busy and invalid file lists blocked without stale fallback')
        dlg=review(panel,PASTE);click(dlg,START);app.finish(dlg)
        assert (f.target/src.name).read_bytes()==src.read_bytes()
        assert (f.target/folder.name/'a.bin').read_bytes()==b'folder-data'
        assert (f.root/'keep.txt').read_bytes()==b'original'
        print('PASS Ctrl+V panel Paste, selected destination, Unicode file + directory over actual loopback SFTP')
        listing(panel,'/target',2)
        print('PASS panel refreshed after upload')
        command(panel,405)
        combo=wait(lambda:g.IsWindowVisible(g.GetDlgItem(panel,425)) and g.GetDlgItem(panel,425),'right panel')
        g.SendMessage(combo,wc.CB_SETCURSEL,0,0)
        g.SendMessage(panel,wc.WM_COMMAND,(wc.CBN_SELCHANGE<<16)|425,combo)
        right=g.GetDlgItem(panel,422)
        wait(lambda:g.IsWindowEnabled(right) and text(panel,421)=='/' and g.SendMessage(right,0x1004,0,0)==2,'same PID, other folder')
        g.PostMessage(right,wc.WM_KEYDOWN,ord('V'),1)
        dlg=wait(reviews,'right review')[0]
        assert text(dlg,301)=='/' and text(panel,401)=='/target' and str(f.port) in text(dlg,304)
        g.PostMessage(dlg,wc.WM_CLOSE,0,0);wait(lambda:not reviews(),'close right review')
        assert not (f.root/src.name).exists()
        print('PASS right list targets its own folder on identical SSH PID')
    finally:app.close()

if __name__=='__main__':
    require_private()
    if not __debug__:raise SystemExit('assertions required')
    with fixture() as f:run(Path(sys.argv[1]),f)
