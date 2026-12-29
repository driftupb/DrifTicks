"""Analytical pin escapes between two placed ICs. Leave unsupported topologies open."""
import math
from shapely.geometry import box
from .synthesis import ACTIVE,at,key,prefix,signal,importance,bounds,touches,expand
from .route_intent import RoutePlan


def faces(point,pose):
    dx,dy=point[0]-pose[0],point[1]-pose[1]
    return (math.copysign(1,dx),0) if abs(dx)>abs(dy) else (0,math.copysign(1,dy))


def corner_paths(a,b,n,m,room):
    # Rays from adjacent faces intersect. A shared cut length preserves lane order.
    ax,ay=a;bx,by=b
    if n[0]*m[0]+n[1]*m[1]==0:
        l=(bx-ax)*n[0]+(by-ay)*n[1]
        r=(ax-bx)*m[0]+(ay-by)*m[1]
        if min(l,r)>room:
            for f in (min(1.,3*room/(min(l,r)-room)),1.,.75,.5,.25):
                cut=f*(min(l,r)-room)
                yield [(ax+(l-cut)*n[0],ay+(l-cut)*n[1]),
                       (bx+(r-cut)*m[0],by+(r-cut)*m[1])]
    elif n==(-m[0],-m[1]):
        depth=(bx-ax)*n[0]+(by-ay)*n[1]
        cross=abs((bx-ax)*n[1]-(by-ay)*n[0])
        if depth>=cross+2*room:
            for f in (.5,.25,.75):
                d=room+f*(depth-cross-2*room)
                yield [(ax+d*n[0],ay+d*n[1]),
                       (bx-(depth-cross-d)*n[0],by-(depth-cross-d)*n[1])]


def reserve_access(h):
    plans=[]
    routed={t['net'] for t in h.routes.tracks}
    for net,pads in sorted(h.nets.items()):
        if not signal(net) or net in routed:continue
        peers=[(r,p) for r,p in pads if prefix(r) in ACTIVE]
        if len(peers)!=2 or peers[0][0]==peers[1][0]:continue
        if not all(p['is_smd'] and p['num'] for _,p in peers):continue
        plans.append((net,peers))
    report=[]
    for net,peers in sorted(plans,key=lambda q:(-importance(q[0]),key(q[1][0][0]),key('P'+q[1][0][1]['num']))):
        (r,p),(u,q)=peers
        src=r+'.'+p['num'];dst=u+'.'+q['num']
        if r not in h.fixed or u not in h.fixed:
            report.append(dict(net=net,endpoints=[src,dst],status='deferred cell'))
            continue
        a=at(p,h.fixed[r]);b=at(q,h.fixed[u])
        n=faces(a,h.fixed[r]);m=faces(b,h.fixed[u])
        rec=dict(net=net,endpoints=[src,dst],status='no facing escape')
        report.append(rec)
        if importance(net)<3:
            rec['status']='deferred'
            continue
        room=max(p['w'],p['h'],q['w'],q['h'])/2+.5
        for pts in corner_paths(a,b,n,m,room):
            rec['status']='blocked'
            path=RoutePlan(h.rich,h.fixed)
            try:path.path(src,.155,src,*pts,dst)
            except ValueError:continue
            line=path.lines[0][2]
            if any(k not in (r,u) and line.intersects(box(*expand(bounds(h.parts[k],pose),.22)))
                   for k,pose in h.fixed.items()):continue
            if any(line.distance(l)<.22+(.155+w)/2 for _,w,l in h.routes.lines):continue
            if path.pad_conflicts(h.rich,h.fixed,.2):continue
            h.routes.lines.extend(path.lines)
            h.routes.tracks.extend(path.tracks)
            rec.update(status='reserved',length_mm=round(line.length,4))
            break
    return report


def local_taps(h):
    """Place centered probes on routed segments with room for their actual pad."""
    booked={r:bounds(h.parts[r],pose) for r,pose in h.fixed.items()}
    for tr in sorted(h.routes.tracks,key=lambda v:-math.hypot(v['x2']-v['x1'],v['y2']-v['y1'])):
        for ref,p in h.nets[tr['net']]:
            if prefix(ref)!='TP' or ref in h.fixed:continue
            if p['lx'] or p['ly'] or not p['is_smd']:continue
            for f in (.5,.25,.75):
                xy=[round(tr[m+'1']*(1-f)+tr[m+'2']*f,5) for m in 'xy']
                pose=xy+[0]
                rect=expand(bounds(h.parts[ref],pose),.16)
                if any(touches(rect,r) for r in booked.values()):continue
                if any(n!=tr['net'] and l.intersects(box(*rect)) for n,w,l in h.routes.lines):continue
                h.commit(ref,pose,'inline probe',0.)
                booked[ref]=rect
                break
