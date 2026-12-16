"""Finds the ring signal in memory again, e.g. after a game update. Mines with the screen version while
comparing memory at each ring colour (read-only):  python ring.py 480   (seconds)
"""
import sys,time,argparse,os,collections
sys.dont_write_bytecode=True
import screen_miner as am
from memlib import *
LAB='YBR'
class Scan:
    def __init__(s,mem):
        s.m=mem; s.R=[(b,z) for b,z,_ in mem.regions() if 2**20<=z<=2**23]; s.off=np.r_[0,np.cumsum([z//4 for _,z in s.R])]
        s.first=None; s.addr=None; s.n=collections.Counter()
    def codes(s,i):
        b,z=s.R[i]; d=s.m.read(b,z)
        if d is None: return np.full(z//4,255,np.uint8)
        v=d.view(np.uint32); return np.where(v<200,v,255).astype(np.uint8)
    def snap(s,c,q=None):
        t=time.time()
        if s.first is None:
            s.mm=np.memmap('first.u8',np.uint8,'w+',shape=int(s.off[-1])); 
            for i in range(len(s.R)): s.mm[s.off[i]:s.off[i+1]]=s.codes(i)
            s.first=c; kept='baseline'
        elif s.addr is None and c==s.first:
            k=0
            for i in range(len(s.R)):
                a=s.mm[s.off[i]:s.off[i+1]]; a[a!=s.codes(i)]=255; k+=int((a!=255).sum())
            kept=k
        elif s.addr is None:
            A=[];V=[];W=[]
            for i in range(len(s.R)):
                a=np.array(s.mm[s.off[i]:s.off[i+1]]); q=s.codes(i); k=np.flatnonzero((a!=255)&(q!=255)&(a!=q))
                A.append(np.uint64(s.R[i][0])+k.astype(np.uint64)*np.uint64(4)); V.append(a[k]); W.append(q[k])
            s.addr=np.concatenate(A); s.val=np.full((3,len(s.addr)),255,np.uint8); s.val[LAB.index(s.first)]=np.concatenate(V); s.val[LAB.index(c)]=np.concatenate(W); s.miss=np.zeros(len(s.addr),np.uint8); kept=len(s.addr)
        else:
            s.apply(c,s.now() if q is None else q); kept=len(s.addr)
        s.n[c]+=1; am.log('SNAP',c,'kept',kept,'%.0fs'%(time.time()-t),dict(s.n))
        if s.addr is not None: np.savez('cand.npz',addr=s.addr,val=s.val)
        if s.addr is not None and len(s.addr)<40: 
            for a,v in zip(s.addr,s.val.T): am.log('   ',hex(a),'Y,B,R =',v.tolist())
    def apply(s,c,q):
        j=LAB.index(c); old=s.val[j]; bad=(q==255)|((old!=255)&(old!=q)); s.miss+=bad
        s.val[j]=np.where((old==255)&(q!=255),q,old)
        same=(s.val[0]!=255)&(s.val[1]!=255)&(s.val[2]!=255)&((s.val[0]==s.val[2])|(s.val[1]==s.val[2]))
        ok=(s.miss<=(1 if len(s.addr)<200000 else 0))&~(same if s.n['R']>=1 else np.zeros_like(same))
        s.addr=s.addr[ok]; s.val=s.val[:,ok]; s.miss=s.miss[ok]
    def now(s):
        q=np.full(len(s.addr),255,np.uint8)
        if len(s.addr)<3000:
            for i,a in enumerate(s.addr):
                d=s.m.read(int(a),4)
                if d is not None: v=int(d.view(np.uint32)[0]); q[i]=v if v<200 else 255
            return q
        B=np.array([b for b,_ in s.R],np.uint64); r=np.searchsorted(B,s.addr,side='right')-1
        for i in np.unique(r):
            k=r==i; q[k]=s.codes(i)[((s.addr[k]-B[i])//np.uint64(4)).astype(int)]
        return q
class M(am.Miner):
    def steady(s,c,n=7):
        h=''.join(s.look()[0] for _ in range(n)); return c in h and not set(h)-{c,'.'}
    def read(s):
        c,h=super().read()
        if c in LAB and s.steady(c):
            snap=(sc.n[c]<3 or (sc.addr is not None and len(sc.addr)<50000 and sc.n[c]<15)) and not (sc.addr is None and c==sc.first and sc.n[c]>=3)
            if c=='R':
                s.red_values=sc.now() if sc.addr is not None else None
            elif snap:
                s.e.release(); sc.snap(c)
                if not s.steady(c): am.log('  WARNING label changed during scan')
        elif c=='.' and sc.addr is not None and len(sc.addr)<40: am.log('   at none:',sc.now().tolist())
        return c,h
    red_values=None
    def dig(s):
        q,s.red_values=s.red_values,None; n=super().dig()
        if n>0 and q is not None: sc.snap('R',q)
        return n
sc=Scan(Mem(2)); am.log('regions',len(sc.R),'GB %.2f'%(int(sc.off[-1])*4/2**30))
e=am.Emulator(2)
try:
    m=M(e,argparse.Namespace(max_rewards=0,dry_run=False,digs_per_spot=6,screen_only=True)); T=time.time()+float(sys.argv[1]); o=e.shot
    def shot(pace=.2):
        if time.time()>T: raise am.Stop('time up')
        return o(pace)
    e.shot=shot; m.run()
except am.Stop as x: am.log('STOPPED',x)
finally: e.release()
