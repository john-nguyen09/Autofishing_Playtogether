"""Read-only access to an LDPlayer VM process."""
import ctypes, subprocess, numpy as np
from ctypes import wintypes as w
k=ctypes.WinDLL('kernel32',use_last_error=True)
k.OpenProcess.restype=w.HANDLE
class MBI(ctypes.Structure):
    _fields_=[('Base',ctypes.c_uint64),('ABase',ctypes.c_uint64),('AP',w.DWORD),('a',w.DWORD),('Size',ctypes.c_uint64),('State',w.DWORD),('Prot',w.DWORD),('Type',w.DWORD),('b',w.DWORD)]
k.VirtualQueryEx.argtypes=[w.HANDLE,ctypes.c_uint64,ctypes.POINTER(MBI),ctypes.c_size_t]; k.VirtualQueryEx.restype=ctypes.c_size_t
k.ReadProcessMemory.argtypes=[w.HANDLE,ctypes.c_uint64,ctypes.c_void_p,ctypes.c_size_t,ctypes.POINTER(ctypes.c_size_t)]
def vm_pid(index):
    for l in subprocess.run([r'C:\LDPlayer\LDPlayer9\ldconsole.exe','list2'],stdout=subprocess.PIPE).stdout.decode('utf8','ignore').splitlines():
        p=l.split(',')
        if p[0]==str(index): return int(p[6])
class Mem:
    def __init__(s,index):
        s.pid=vm_pid(index); s.h=k.OpenProcess(0x0410,False,s.pid)   # QUERY_INFORMATION | VM_READ only
        if not s.h: raise OSError('OpenProcess failed, error %d'%ctypes.get_last_error())
    def regions(s):
        a=0;m=MBI();out=[]
        while k.VirtualQueryEx(s.h,a,ctypes.byref(m),ctypes.sizeof(m)):
            if m.State==0x1000 and m.Prot&0xCC and not m.Prot&0x100: out.append((m.Base,m.Size,m.Type))
            a=m.Base+m.Size
        return out
    def read(s,a,n):
        b=np.empty(n,np.uint8); g=ctypes.c_size_t()
        ok=k.ReadProcessMemory(s.h,a,b.ctypes.data,n,ctypes.byref(g))
        return b if ok and g.value==n else None
psapi=ctypes.WinDLL('psapi'); psapi.QueryWorkingSetEx.argtypes=[w.HANDLE,ctypes.c_void_p,w.DWORD]
def resident(m,base,size,step=4096):
    """Boolean per sampled page: is it in RAM right now?"""
    n=size//step; a=np.zeros((n,2),np.uint64); a[:,0]=base+np.arange(n,dtype=np.uint64)*np.uint64(step)
    for i in range(0,n,65536):
        c=np.ascontiguousarray(a[i:i+65536]); psapi.QueryWorkingSetEx(m.h,c.ctypes.data,c.nbytes); a[i:i+65536]=c
    return (a[:,1]&np.uint64(1)).astype(bool)
def chunks(m,minsize=2**20,n=2**22,regions=None):
    """Yield (address, bytes) for the parts that are in RAM, in 4 MB pieces (pages not in RAM read as 0)."""
    for b,s,_ in (regions or sorted(m.regions())):
        if s<minsize: continue
        r=resident(m,b,s)
        for o in range(0,s,n):
            rr=r[o//4096:(o+n)//4096]
            if not rr.any(): continue
            L=min(n,s-o)
            if rr.mean()>.9: d=m.read(b+o,L)
            else:
                d=np.zeros(L,np.uint8); e=np.flatnonzero(np.diff(np.r_[0,rr.astype(np.int8),0]))
                for i,j in zip(e[::2],e[1::2]):
                    q=m.read(b+o+i*4096,(j-i)*4096)
                    if q is not None: d[i*4096:j*4096]=q
            if d is not None: yield b,b+o,d
