"""Loopback timing includes SFTP setup, not UI. Verify hashes outside timed spans."""
import hashlib
import os
import sys
import time
import ctypes as c
from remote_abi_test import build,fixture,args,arr,Progress,Entry,A,W,I,P

def digest(path):
    if path.is_dir():
        return {p.name:digest(p) for p in path.iterdir()}
    with path.open('rb') as f:
        return hashlib.file_digest(f,'sha256').digest()

def bench(dll):
    run=c.CDLL(dll).remote_run
    run.argtypes=[A,I]*5+[W,P,Progress,Entry,W,I]
    run.restype=I
    with fixture() as a,fixture() as b:
        local=a.tmp/'downloads';local.mkdir()
        bulk=a.target/'bulk.bin';small=a.target/'small';small.mkdir()
        with bulk.open('wb') as f:
            for _ in range(128):f.write(os.urandom(1048576))
        for i in range(1000):(small/f'{i}.bin').write_bytes(os.urandom(1024))
        for item,amount,unit in [(bulk,128,'MiB/s'),(small,1000,'files/s')]:
            expected=digest(item)
            for dst,base in [(None,local),(b,b.target)]:
                err=c.create_unicode_buffer(512)
                inputs=(*arr(args(a)),None,0,*arr(args(dst)),None,0,*arr(['/target/'+item.name]),
                        '/target' if dst else str(local),None,Progress(lambda *_:True),Entry(lambda *_:True),err,len(err))
                start=time.perf_counter();code=run(*inputs);wall=time.perf_counter()-start
                assert code==0,(code,err.value)
                assert expected==digest(base/item.name)
                print('A ->', 'B' if dst else 'PC',item.name,round(wall,3),'sec',round(amount/wall,2),unit,'SHA256 OK',flush=True)

if __name__=='__main__':
    build(__file__) if len(sys.argv)==1 else bench(sys.argv[1])