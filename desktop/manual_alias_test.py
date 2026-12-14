"""Separate host key alias, with an explicit config and no production hosts."""
from upload_test import UploadApp,drop,fixture,windows,wait,g,Path,sys,os
with fixture() as f:
    app=UploadApp(Path(sys.argv[1]).resolve(),f)
    try:
        cfg=f.app/'test.conf'
        cfg.write_text(f'Host localdemo\n HostName 127.0.0.1\n User demo\n Port {f.port}\n HostKeyAlias localdemo\n IdentityFile "{Path(f.key).as_posix()}"\n IdentitiesOnly yes\n IdentityAgent none\n UserKnownHostsFile "{(f.app/"known_hosts").as_posix()}"\n GlobalKnownHostsFile none\n StrictHostKeyChecking yes\nHost *\n IdentitiesOnly yes\n',encoding='utf8')
        (f.app/'known_hosts').write_bytes(b'localdemo '+f.host_public_key)
        client=Path(os.environ['SystemRoot'])/'System32/OpenSSH/ssh.exe'
        for c in f'"{client}" -F "{cfg}" localdemo\r':g.PostMessage(app.h,258,ord(c),0)
        wait(f.ready.is_set,'SSH child connected',8)
        p=f.tmp/'sample.txt';p.write_bytes(b'alias-verified')
        drop(app.h,[p]);dlg=wait(lambda:windows(app.p.pid,'VulporynUpload'),'manual ssh alias not recognized',3)[0]
        assert not f.written
        g.SendMessage(g.GetDlgItem(dlg,301),12,0,'/target');g.PostMessage(dlg,273,302,0);app.finish(dlg)
        assert (f.target/p.name).read_bytes()==p.read_bytes()
        print('PASS: typed alias, HostKeyAlias, pinned key, confirmed SFTP bytes')
    finally:app.close()
