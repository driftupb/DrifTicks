"""Discover two-conductor cells by incidence, then price escape access before infill.

The canonical drawing looks inward from an edge. Coordinates are transformed back
into the board frame. Unsupported orderings are reported rather than crossed.
"""
from collections import defaultdict
import math
from .synthesis import key, prefix, at, rel, signal, bounds, expand, touches, ANGLES, rotate_local_xy
from .route_intent import RoutePlan


def devices(h,net,kinds):
    return [(r,p) for r,p in h.nets[net] if prefix(r) in kinds]


def patterns(h):
    for jack in sorted(h.mechanical,key=key):
        if prefix(jack) not in ('J','P'):continue
        incoming=defaultdict(dict)
        for p in h.parts[jack]['pads']:
            if not signal(p['net']):continue
            for diode,pin in devices(h,p['net'],{'D'}):
                incoming[diode][p['net']]=pin
        for diode,ins in incoming.items():
            if len(ins)!=2:continue
            ends=defaultdict(list)
            for p in h.parts[diode]['pads']:
                n=p['net']
                if not signal(n):continue
                if n in ins:
                    for u,q in devices(h,n,{'U','IC'}):ends[u].append((p,None,None,None,q))
                else:
                    for r,a in devices(h,n,{'R'}):
                        for b in h.parts[r]['pads']:
                            if b['net']==n or not signal(b['net']):continue
                            for u,q in devices(h,b['net'],{'U','IC'}):
                                ends[u].append((p,r,a,b,q))
            for u,lanes in ends.items():
                if (len(lanes)==2 and lanes[0][0]['net']!=lanes[1][0]['net']
                        and bool(lanes[0][1])==bool(lanes[1][1])):
                    yield jack,diode,list(ins.values()),u,lanes


def name(r,p):
    return r+'.'+p['num']


class Frame:
    def __init__(self,h,j):
        self.h=h
        self.j=j
        l,t,r,b=bounds(h.parts[j],h.fixed[j])
        self.angle=min([(t-h.t,0),(h.b-b,180),(l-h.l,270),(h.r-r,90)])[1]
        self.inward=lambda xy:rotate_local_xy(*xy,self.angle)
        self.world=lambda xy:rotate_local_xy(*xy,-self.angle)
        self.edge=max(self.inward((x,y))[1] for x in (l,r) for y in (t,b))

    def pose(self,x,y,a):
        return [*self.world((x,y)),(a-self.angle)%360]

    def pos(self,p):
        return self.inward(at(p,self.h.fixed[self.j]))


def aligned(pads,angle):
    xy=[rel(p,angle) for p in pads]
    return abs(xy[0][1]-xy[1][1])<1.e-5 and abs(xy[0][0]-xy[1][0])>.1


def pair_candidates(h,pattern):
    j,d,ins,u,lanes=pattern
    frame=Frame(h,j)
    series=bool(lanes[0][1])
    contacts={p['net']:[q for k,q in h.nets[p['net']] if k==j] for p in ins}
    middle=sum(frame.pos(p)[0] for group in contacts.values() for p in group)/sum(map(len,contacts.values()))
    for da in ANGLES:
        if not aligned(ins,da) or not aligned([z[0] for z in lanes],da):continue
        if series and rel(ins[0],da)[1]>=rel(lanes[0][0],da)[1]:continue
        ordered=sorted(lanes,key=lambda z:rel(z[0],da)[0])
        inputs=sorted(ins,key=lambda p:rel(p,da)[0])
        # Each duplicated connector contact escapes from the outer occurrence.
        src=[sorted(contacts[p['net']],key=lambda q:frame.pos(q)[0]) for p in inputs]
        if frame.pos(src[0][0])[0]>=frame.pos(src[1][-1])[0]:continue
        L,T,R,B=bounds(h.parts[d],[0,0,da])
        dy=frame.edge-T+.55
        dx=middle-sum(rel(p,da)[0] for p in inputs)/2
        for ua in ANGLES:
            targets=[e[-1] for e in ordered]
            if not aligned(targets,ua):continue
            q0,q1=[rel(p,ua) for p in targets]
            if q0[0]>=q1[0] or (series and q0[1]>=0):continue
            ul,ut,ur,ub=bounds(h.parts[u],[0,0,ua])
            # Sweep center offsets and depth instead of prescribing a device pose.
            if series:
                center=frame.inward(h.center)
                offsets=[0.,(center[0]+(q0[0]+q1[0])/2-middle)*.5,
                         center[0]+(q0[0]+q1[0])/2-middle]
                depths=[center[1]+s*(ub-ut) for s in (-.25,0,.25)]
            else:
                offsets=[0.]
                depths=[dy+B-ut+sep for sep in (3.,5.,8.)]
            for depth in depths:
                for offset in offsets:
                    ux=middle+offset-(q0[0]+q1[0])/2
                    f={d:frame.pose(dx,dy,da),u:frame.pose(ux,depth,ua)}
                    if series:
                        # Two axial packages perpendicular to the row of IC pins.
                        rp=ordered[0]
                        ra=next((a for a in ANGLES if rel(rp[2],a)[1]<rel(rp[3],a)[1]-.1),None)
                        if ra is None:continue
                        rl,rt,rr,rb=bounds(h.parts[rp[1]],[0,0,ra])
                        pitch=rr-rl+.25
                        for i,(_,r,_,_,_) in enumerate(ordered):
                            f[r]=frame.pose(middle+offset+(i-.5)*pitch,depth+ut-rb-1.,ra)
                    if any(r in h.fixed for r in f):continue
                    bb=[bounds(h.parts[r],pose) for r,pose in f.items()]
                    if any(l<h.l+1 or t<h.t+1 or a>h.r-1 or b>h.b-1 for l,t,a,b in bb):continue
                    if any(touches(expand(rect,.15),z) for i,rect in enumerate(bb)
                           for z in list(h.blocks.values())+bb[:i]+h.clear):continue
                    for bump in ([0,.25,-.25,.5,-.5,.75,-.75] if series else [0]):
                        trial=f.copy()
                        if series:
                            for _,r,_,_,_ in ordered:
                                x,y,angle=f[r]
                                sx,sy=frame.world((pitch*bump,0))
                                trial[r]=[x+sx,y+sy,angle]
                        yield frame,ordered,inputs,src,trial,offset


def compile_candidate(h,pattern,choice):
    frame,lanes,inputs,src,f,offset=choice
    j,d,_,u,_=pattern
    series=bool(lanes[0][1])
    w=.15 if series else .20
    poses={**h.fixed,**f}
    plan=RoutePlan(h.rich,poses)
    def xy(k):return frame.inward(plan.xy(k))
    def path(*points):
        plan.path(points[0],w,*[frame.world(p) if not isinstance(p,str) else p for p in points])
    for i,((dp,r,ra,rb,q),p,contacts) in enumerate(zip(lanes,inputs,src)):
        side=2*i-1
        outer=name(j,contacts[0 if not i else -1])
        pad=name(d,p)
        x,y=xy(outer);a,b=xy(pad)
        if len(contacts)==2:
            other=name(j,contacts[-1 if not i else 0])
            pad_depth=max(contacts[0]['w'],contacts[0]['h'])/2
            bridge=y+side*(pad_depth+.4)
            path(outer,(x,bridge),(xy(other)[0],bridge),other)
            start=max(bridge,y+pad_depth+.4)
        elif len(contacts)==1:start=(y+b-abs(a-x))/2
        else:raise ValueError('unsupported connector pad multiplicity')
        path(outer,(x,start),(a,start+abs(a-x)),pad)
        target=name(u,q)
        tx,ty=xy(target)
        if not r:
            # Stay outside the shared shunt pad, then converge on the final pitch.
            bend=ty-abs(tx-a)-max(q['w'],q['h'])/2-.45
            if bend<=b:raise ValueError('insufficient escape depth')
            cy=frame.inward(f[u][:2])[1]
            if ty>cy:
                # The bus pins are on the far row. Approach through the package
                # center from the outside of the near row, leaving VCC/GND free.
                row=frame.inward(f[u][:2])[0]
                outer_x=max(abs(frame.inward(at(z,f[u]))[0]-row)+min(z['w'],z['h'])/2
                            for z in h.parts[u]['pads'])+.6
                flank=row+side*outer_x
                step=min(.42,abs(flank-tx)/3)
                path(pad,(a,b+.9),(flank,b+.9+abs(flank-a)),(flank,cy-step),
                     (flank-side*step,cy),(tx+side*step,cy),(tx,cy+step),target)
            else:
                path(pad,(a,bend),(tx,bend+abs(tx-a)),target)
            continue
        top=name(r,ra);bottom=name(r,rb)
        pin=name(d,dp)
        x,y=xy(pin);a,b=xy(top)
        # Parallel straight sections plus a common 45 degree jog. Correct each
        # intercept for perpendicular separation on the diagonal.
        pitch=w+.22
        c=sum(xy(name(d,e[0]))[0] for e in lanes)/2
        z=sum(xy(name(e[1],e[2]))[0] for e in lanes)/2
        h0=side*pitch/2
        launch=y+max(dp['w'],dp['h'])/2+.32
        exit_y=launch+abs(c+h0-x)
        finish=b-max(ra['w'],ra['h'])/2-.32-abs(a-z-h0)
        bend=(exit_y+finish-abs(z-c))/2-math.copysign(1,z-c)*h0*(math.sqrt(2)-1)
        if bend<exit_y or bend+abs(z-c)>finish:raise ValueError('insufficient parallel length')
        path(pin,(x,launch),(c+h0,exit_y),(c+h0,bend),(z+h0,bend+abs(z-c)),
             (z+h0,finish),(a,b-max(ra['w'],ra['h'])/2-.32),top)
        x,y=xy(bottom)
        path(bottom,(x,y+.55),(tx,y+.55+abs(x-tx)),target)
    if plan.collisions() or plan.pad_conflicts(h.rich,{k:poses[k] for k in [j,*f]}):raise ValueError('blocked copper')
    return plan


def check_bank(h,pat,choice,plan):
    u=pat[3]
    f=choice[4]
    poses={**h.fixed,**f}
    # Resolve the bypass row before accepting an apparently short pair.
    if h.load[u]>=5:
        from .pin_bank import solve_pin_bank
        fp=h.parts[u]
        anchor=dict(fp,pads=[dict(p,x=at(p,f[u])[0],y=at(p,f[u])[1]) for p in fp['pads']])
        obstacles={r:bounds(h.parts[r],pose) for r,pose in poses.items()}
        caps=[(h.parts[r],b) for r,b in h.bindings.items() if b['target_ic']==u]
        bank=solve_pin_bank(anchor,caps,obstacles,h.rich['board_bbox_mm'],.15,1.)
        if not bank:raise ValueError('bypass row infeasible')
        if plan.pad_conflicts(h.rich,{r:[x,y,a] for r,x,y,a in bank},.20):
            raise ValueError('bypass blocks escape')


def compile_pairs(h):
    h.interfaces=[]
    for pat in sorted(patterns(h),key=lambda p:(not p[-1][0][1],key(p[0]))):
        jack,diode,_,u,_=pat
        rec=dict(port=jack,protection=diode,device=u,feasible=0,rejections={})
        h.interfaces.append(rec)
        options=[]
        # Compare legal translations and lane offsets. Rank inexpensive geometry
        # first and prune candidates whose lower bound already exceeds the winner.
        def lower(choice):
            f=choice[4]
            return math.sqrt(len(h.parts[u]['pads']))*math.dist(h.center,f[u][:2])*.35
        for choice in sorted(pair_candidates(h,pat),key=lower):

            try:plan=compile_candidate(h,pat,choice)
            except ValueError as exc:
                why=str(exc)
                rec['rejections'][why]=rec['rejections'].get(why,0)+1
                continue
            rec["screened"]=rec.get("screened",0)+1
            f=choice[4]
            score=sum(l.length for n,w,l in plan.lines)+lower(choice)
            options.append((score,choice,plan))
        for score,choice,p in sorted(options,key=lambda o:o[0]):
            try:
                check_bank(h,pat,choice,p)
            except ValueError as exc:
                why=str(exc)
                rec['rejections'][why]=rec['rejections'].get(why,0)+1
                continue
            if p.pad_conflicts(h.rich,h.fixed):
                continue
            rec['feasible']+=1
            f=choice[4]
            for r,pose in f.items():h.commit(r,pose,'paired interface',h.halo(r) if r==u else .25)
            h.routes.lines.extend(p.lines)
            h.routes.tracks.extend(p.tracks)
            h.clear.extend(p.envelopes())
            rec.update(score=round(score,4),segments=len(p.tracks))
            break
