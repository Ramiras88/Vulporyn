from files_test import *
from manual_ssh_test import text,connect,command
from ssh_manager_test import capture

def run_tabs(exe,a,b):
    known=a.app/'known_hosts';known.write_bytes(known.read_bytes()+(b.app/'known_hosts').read_bytes())
    (a.target/'source.txt').write_bytes(b'test A');(b.target/'unrelated.txt').write_bytes(b'preserve')
    app=UploadApp(exe,a)
    def switch(n):g.PostMessage(app.h,260,48+n,1<<29|1);time.sleep(.4)
    def open_files():
        g.PostMessage(app.h,273,213,0);h=wait(lambda:windows(app.p.pid,'VulporynFiles'),'browser')[0]
        wait(lambda:text(h,401).startswith('/') and not g.IsWindowEnabled(g.GetDlgItem(h,409)),'directory');return h
    def go(h):
        edit=g.GetDlgItem(h,401);g.SendMessage(edit,12,0,'/target');g.PostMessage(edit,256,13,1);time.sleep(.4)
        wait(lambda:not g.IsWindowEnabled(g.GetDlgItem(h,409)) and text(h,401)=='/target','navigate')
    try:
        child=connect(app,a,command(a,False));app.connect(b);switch(1);left=open_files();go(left)
        switch(2);assert not g.IsWindowVisible(left),'SFTP from previous tab overlays wrong terminal'
        right=open_files();assert text(right,401)=='/';go(right);switch(1)
        assert g.IsWindowVisible(left) and not g.IsWindowVisible(right) and text(left,401)=='/target'
        g.PostMessage(left,16,0,0);wait(lambda:not g.IsWindow(left),'close');left=open_files();assert text(left,401)=='/target'
        print('PASS: independent SFTP state, hide on switch, remember path on reopen')
        g.PostMessage(g.GetDlgItem(left,402),256,36,1);time.sleep(.15);g.PostMessage(left,273,430,0);time.sleep(.15);switch(2)
        g.PostMessage(right,273,431,0);ask=wait(lambda:windows(app.p.pid,'#32770'),'confirm')[0]
        child.terminate();child.wait(5);g.PostMessage(ask,273,6,0);time.sleep(.6)
        assert b.written==0 and not (b.target/'source.txt').exists() and (b.target/'unrelated.txt').read_bytes()==b'preserve'
        print('PASS: stale source guard')
    finally:app.close()
if __name__=='__main__':
    with fixture() as a,fixture() as b:run_tabs(Path(sys.argv[1]).resolve(strict=True),a,b)
