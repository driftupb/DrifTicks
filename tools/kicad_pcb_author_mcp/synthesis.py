"""Schematic-driven hierarchy. No board names, pre-existing poses or reference maps."""
from collections import defaultdict, Counter
import math
import re
import numpy as np
from .clustering import _natural_key as key, _ref_prefix as prefix, _is_gnd_net
from .pcbnew_ops import rotate_local_bbox, rotate_local_xy
from .intent import supply_bindings
from .route_intent import RoutePlan
from .constructive import construct_placement

ACTIVE = {'U','IC','X','Y'}
ANGLES = (0,90,180,270)


def signal(n):
    return bool(n and not n.startswith(('unconnected-', '+','-')) and not _is_gnd_net(n)
                and not re.search(r'(^|/)([AD]?V(DD|SS|CC|BUS)|VREF|GND|V[0-9])', n))


def importance(n):
    leaf=n.split('/')[-1].upper()
    if re.search('CLK|CLOCK|RF_|USB_D|REF[0-9]|SCLK|VCXO',leaf):return 6.
    if re.search('ETH_|ADC_|CAN|SAMP|DOUT|1PPS|TRIG',leaf):return 3.
    return 1.


def rel(p,a):
    return rotate_local_xy(p['lx'],p['ly'],a)


def at(p,pose):
    x,y,a=pose[:3]
    u,v=rel(p,a)
    return x+u,y+v


def bounds(f,pose):
    x,y,a=pose[:3]
    l,t,r,b=rotate_local_bbox(f['local_courtyard_mm'],a)
    return (x+l,y+t,x+r,y+b)


def expand(rect,amount):
    l,t,r,b=rect
    return l-amount,t-amount,r+amount,b+amount


def touches(a,b):
    return min(a[2],b[2])>max(a[0],b[0]) and min(a[3],b[3])>max(a[1],b[1])


class Hierarchy:
    def __init__(self,rich):
        if rich.get('track_count') or rich.get('vias'):
            raise ValueError("A fresh staging board is required")
        self.rich=rich
        self.parts={f['ref']:dict(f,pads=sorted(f['pads'],key=lambda p:(p['num'],p['lx'],p['ly'])))
                    for f in sorted(rich['footprints'],key=lambda f:key(f['ref']))}
        self.rich=dict(rich,footprints=list(self.parts.values()))
        self.l,self.t,self.r,self.b=rich['board_bbox_mm']
        self.center=((self.l+self.r)/2,(self.t+self.b)/2)
        self.fixed={r:[f['x'],f['y'],f['rot_deg']] for r,f in self.parts.items() if f['locked']}
        self.mechanical=set(self.fixed)
        self.anchors={r for r in self.parts if prefix(r) in ACTIVE or prefix(r) in ('J','P','H')}
        self.nets=defaultdict(list)
        for r,f in self.parts.items():
            for p in f['pads']:
                if p['net']:self.nets[p['net']].append((r,p))
        self.bindings=supply_bindings(self.parts,self.parts,sorted(self.anchors,key=key),{})
        self.load=Counter(v['target_ic'] for v in self.bindings.values())
        self.links=defaultdict(list)
        self.decisions=[]
        self.clear=[]
        self.routes=RoutePlan(self.rich,self.fixed)
        self.projections()
        self.blocks={r:bounds(self.parts[r],pose) for r,pose in self.fixed.items()}

    def projections(self):
        # Contract series links, jumpers and protection stages to weighted terminal pairs.
        for r in sorted(self.anchors,key=key):
            for p in self.parts[r]['pads']:
                if not signal(p['net']):continue
                todo=[(p['net'],0)]
                seen=set()
                while todo:
                    n,depth=todo.pop(0)
                    if n in seen:continue
                    seen.add(n)
                    for k,q in self.nets[n]:
                        if k==r:continue
                        if k in self.anchors:
                            w=max(importance(n),importance(p['net']))/(1+depth)
                            # Keeping a transceiver or buffer at its physical
                            # interface outranks reducing aggregate digital span.
                            if prefix(k) in ("J","P") and len(self.parts[k]["pads"])<40:
                                w*=5 if depth==0 else 3
                            self.links[r].append((p,k,q,w))
                        elif depth<2 and prefix(k) in ('R','FB','L','C','JP','D','SW'):
                            for j in self.parts[k]['pads']:
                                m=j['net']
                                if m!=n and signal(m) and len(self.nets[m])<=8:
                                    todo.append((m,depth+1))

    def halo(self,r):
        return min(4.0,1.35+.68*math.sqrt(self.load[r])) if prefix(r) in ACTIVE else .6

    def commit(self,r,pose,reason,halo=None):
        self.fixed[r]=list(pose)
        self.blocks[r]=expand(bounds(self.parts[r],pose),self.halo(r) if halo is None else halo)
        self.decisions.append(dict(ref=r,stage=reason,pose=list(pose)))

    def choose(self,r):
        """Generate orientations and centers from local geometry and placed ports only."""
        f=self.parts[r]
        targets=[(p,at(q,self.fixed[k]),w) for p,k,q,w in self.links[r] if k in self.fixed]
        cx,cy=self.center
        xg=np.arange(math.ceil(self.l),self.r,1.)
        yg=np.arange(math.ceil(self.t),self.b,1.)
        best=None
        for slack in (self.halo(r),.65,.18):
            for a in ANGLES:
                l,t,h,b=expand(rotate_local_bbox(f['local_courtyard_mm'],a),slack)
                mask=np.outer((yg+t>=self.t+1)&(yg+b<=self.b-1),(xg+l>=self.l+1)&(xg+h<=self.r-1))
                for u,v,w,z in list(self.blocks.values())+self.clear:
                    mask[yg.searchsorted(v-b):yg.searchsorted(z-t,side='right'),
                         xg.searchsorted(u-h):xg.searchsorted(w-l,side='right')]=False
                iy,ix=np.nonzero(mask)
                if not ix.size:continue
                x,y=xg[ix],yg[iy]
                # Bias large hubs to a central service region. Price back-facing contacts
                # by the distance a surface trace would need to clear the body.
                score=(.25+math.sqrt(len(f['pads'])))*np.hypot(x-cx,y-cy)
                # Favour keeping the shared connector-facing row in pin order.
                groups=defaultdict(list)
                for pin,k,pad,w0 in self.links[r]:
                    if k in self.mechanical and pin['net']==pad['net']:
                        groups[k].append((pin,pad))
                for k,edges in groups.items():
                    if len(edges)<2:continue
                    ax,ay=self.fixed[k][:2]
                    horizontal=abs(ay-cy)>abs(ax-cx)
                    other=0 if horizontal else 1
                    inward=1 if (ay if horizontal else ax)<(cy if horizontal else cx) else -1
                    # Multiple contacts from one edge connector form one service face.
                    # The dominant normal of the row must face the connector.
                    if len(edges)>=3:
                        for pin,pad in edges:
                            dv=rel(pin,a)
                            if dv[1-other]*inward>=0 or abs(dv[1-other])<abs(dv[other]):
                                score+=max(self.r-self.l,self.b-self.t)*10
                    for pin,pad in edges:
                        norm=rel(pin,a)[1-other]*inward
                        if norm>=0:score+=60
                        score+=6*abs((x if horizontal else y)+rel(pin,a)[other]-at(pad,self.fixed[k])[other])

                for p,(tx,ty),weight in targets:
                    dx,dy=rel(p,a)
                    u,v=tx-x-dx,ty-y-dy
                    distance=np.maximum(abs(u),abs(v))+.41421356*np.minimum(abs(u),abs(v))
                    reverse=np.maximum(0,-(u*dx+v*dy)/max(1.,math.hypot(dx,dy)))
                    score+=weight*(distance+.7*reverse)
                i=int(score.argmin())
                opt=(float(score[i]),[float(x[i]),float(y[i]),a])
                if best is None or opt<best:best=opt
            if best:return best[1]
        raise ValueError(f'No legal envelope for {r}')

    def anchor_pass(self,hubs_only=False):
        pending=self.anchors-self.fixed.keys()
        if hubs_only:
            pending={r for r in pending if len(self.parts[r]["pads"])>=16}
        while pending:
            def priority(r):
                count=sum(w for _,k,_,w in self.links[r] if k in self.fixed)
                return (-math.sqrt(len(self.parts[r]['pads']))*2-count,key(r))
            r=min(pending,key=priority)
            self.commit(r,self.choose(r),'projected interfaces')
            pending.remove(r)

    def back_banks(self):
        # Top-side timing access is retained. Other signals are grouped by sheet.
        ground=[]
        pages=defaultdict(list)
        for r,f in self.parts.items():
            if prefix(r)!='TP' or r in self.fixed or len(f['pads'])!=1:continue
            p=f['pads'][0]
            if not p['is_smd'] or p['lx'] or p['ly'] or max(p['w'],p['h'])>1.1 or max(map(abs,f['local_courtyard_mm']))>1.25:continue
            if _is_gnd_net(p['net']):ground.append(r)
            elif p['net'] and importance(p['net'])<3 and any(prefix(k)!='TP' for k,q in self.nets[p['net']]):
                pages[f['sheet_file']].append(r)
        groups=[]
        for page,refs in sorted(pages.items()):
            # A local ground serves two signal pads. Keep unused returns for front access.
            for i in range(0,len(refs),2):
                bank=refs[i:i+2]
                if not ground:break
                points=[]
                for ref in bank:
                    n=self.parts[ref]['pads'][0]['net']
                    points.extend(at(q,self.fixed[k]) for k,q in self.nets[n]
                                  if k in self.fixed and (signal(n) or self.parts[k]['sheet_file']==page))
                if not points:continue
                x,y=np.median(points,axis=0)
                bank.insert(1,ground.pop(0))
                groups.append(dict(name=page,rows=[bank],center=[round(float(x)),round(float(y))],pitch=4.5))
        return groups

    def solve(self):
        from .interface_cells import compile_pairs
        compile_pairs(self)
        self.anchor_pass(hubs_only=True)
        from .access import reserve_access,local_taps
        from .pin_bank import solve_pin_bank
        # Freeze the solved supply banks as part of the IC, not as late obstacles.
        for u in sorted(self.anchors,key=key):
            if u not in self.fixed:continue
            caps=[(self.parts[r],b) for r,b in self.bindings.items() if b['target_ic']==u]
            if len(caps)<5:continue
            f=self.parts[u]
            anchor=dict(f,pads=[dict(p,x=at(p,self.fixed[u])[0],y=at(p,self.fixed[u])[1]) for p in f['pads']])
            obs={r:bounds(self.parts[r],v) for r,v in self.fixed.items()}
            row=solve_pin_bank(anchor,caps,obs,self.rich['board_bbox_mm'],.15,1.)
            if row:
                for r,x,y,a in row:self.commit(r,[x,y,a],'joint pin bank',0)
        access=reserve_access(self)
        self.clear=self.routes.envelopes()
        local_taps(self)
        self.anchor_pass()
        banks=self.back_banks()
        res=construct_placement(self.rich,self.fixed,{'defer_test_points':True},
                                probe_banks=banks,route_plan=self.routes)
        poses={p['ref']:[p['x'],p['y'],p['rot_deg'],p.get('layer','F.Cu')] for p in res['footprints']}
        conflicts=self.routes.pad_conflicts(self.rich,poses)
        res.update(access=access,stages=self.decisions,mechanical=sorted(self.mechanical,key=key),tracks=self.routes.tracks,
                   inferred_banks=banks,route_pad_conflicts=conflicts,interfaces=self.interfaces)
        res['ok']=bool(res['ok'] and not conflicts and len(poses)==len(self.parts))
        return res


def synthesize_layout(rich):
    return Hierarchy(rich).solve()
