"""Exercise the actual ConPTY client against a disposable single-user fixture only."""
from pathlib import Path
import os,subprocess,tempfile,sys
from ssh_fixture import fixture

def run(test):
    with tempfile.TemporaryDirectory(prefix='vp ssh ',dir='D:/AI/Hermes/cache/scratch') as temp, fixture() as f:
        prefix=f'[127.0.0.1]:{f.port} '.encode()
        records=prefix+f.host_public_key
        known=Path(temp)/'known_hosts'
        known.write_bytes(records)
        env=dict(os.environ,VULPORYN_TEST_DIR=temp,VP_FIXTURE_PORT=str(f.port),VP_FIXTURE_KEY=str(f.key))
        def check():
            result=subprocess.run([test,'--ignored','pinned_loopback','--nocapture'],env=env,capture_output=True,timeout=32)
            print((result.stdout+result.stderr).decode('utf8','replace')[:820])
            print('sessions:',f.events.count('ready'));result.check_returncode()
        check()
        # A second ephemeral server supplies a different pin, never a real credential.
        with fixture() as other:
            known.write_bytes(prefix+other.host_public_key)
            assert known.read_bytes()!=records
            bad=known.read_bytes();env['VP_BAD_PIN']='1';check()
            assert f.events.count('ready')==2 and known.read_bytes()==bad
if __name__=='__main__':run(str(Path(sys.argv[1]).resolve()))
