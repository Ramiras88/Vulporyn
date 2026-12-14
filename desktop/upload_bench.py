"""Local Windows → loopback SFTP comparison; not a WAN speed claim."""
from upload_test import UploadApp,tree,fixture,Path,subprocess,sys,os,time

def run(exe,f):
    src=f.tmp/'bench';src.mkdir()
    bulk=src/'bulk.bin';small=src/'small';small.mkdir()
    with bulk.open('wb') as stream:
        for _ in range(128):stream.write(os.urandom(1024**2))
    for i in range(1000):(small/f'{i}.bin').write_bytes(os.urandom(1024))
    baseline=f.root/'baseline';baseline.mkdir()
    app=UploadApp(exe,f)
    try:
        app.connect(f)
        client=Path(os.environ['SystemRoot'])/'System32/OpenSSH/sftp.exe'
        for item in [bulk,small]:
            start=time.monotonic();app.finish(app.start([item]));elapsed=time.monotonic()-start
            target=f.target/item.name
            assert target.exists() and ((tree(item)==tree(target)) if item.is_dir() else item.read_bytes()==target.read_bytes())
            print('Vulporyn incl UI',item.name,round(elapsed,3),'sec',round((1000 if item.is_dir() else 128)/elapsed,2),'files/s' if item.is_dir() else 'MiB/s',flush=True)
            if client.is_file():
                cmd=[client,'-b','-','-F','none','-o','GlobalKnownHostsFile=none','-o','StrictHostKeyChecking=yes','-o','IdentitiesOnly=yes','-o','IdentityAgent=none','-o',f'UserKnownHostsFile="{(f.app/"known_hosts").as_posix()}"','-i',f.key,'-P',str(f.port),'demo@127.0.0.1']
                start=time.monotonic();res=subprocess.run(cmd,cwd=src,input=f'put -R {item.name} /baseline/\n'.encode(),capture_output=True,timeout=120);elapsed=time.monotonic()-start
                if res.returncode:print('baseline rejected:',res.stderr[-250:]);continue
                target=baseline/item.name
                assert target.exists() and ((tree(item)==tree(target)) if item.is_dir() else item.read_bytes()==target.read_bytes())
                print('OpenSSH batch',item.name,round(elapsed,3),'sec',round((1000 if item.is_dir() else 128)/elapsed,2),'files/s' if item.is_dir() else 'MiB/s',flush=True)
    finally:app.close()
if __name__=='__main__':
    with fixture() as f:run(Path(sys.argv[1]).resolve(strict=True),f)
