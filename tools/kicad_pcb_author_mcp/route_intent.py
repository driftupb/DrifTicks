"""Compile explicit copper paths on a set of fixed KiCad poses before infill."""
from math import ceil, hypot, isfinite
from shapely.geometry import LineString, box
from .pcbnew_ops import rotate_local_xy


class RoutePlan:
    def __init__(self, rich, fixed):
        self.pads = {}
        self.tracks = []
        self.lines = []
        self.bounds = rich['board_bbox_mm']
        for f in rich['footprints']:
            r = f['ref']
            if r not in fixed:
                continue
            x, y, angle = fixed[r]
            if f['layer'] != 'F.Cu' or angle % 90:
                raise ValueError(f'Unsupported fixed pose for {r}')
            for p in f['pads']:
                dx,dy = rotate_local_xy(p['lx'],p['ly'],angle)
                self.pads.setdefault(r+'.'+p['num'],[]).append((p['net'],(round(x+dx,5), round(y+dy,5))))

    def terminal(self, key):
        ends = self.pads.get(key, [])
        if len(ends) != 1 or not ends[0][0] or ends[0][0].startswith('unconnected-'):
            raise ValueError(f'A unique connected pad is required: {key}')
        return ends[0]

    def xy(self, key):
        return self.terminal(key)[1]

    def path(self, terminal, width, *vertices):
        net = self.terminal(terminal)[0]
        if not isfinite(width) or width <= 0 or len(vertices)<2:
            raise ValueError('Invalid trace specification')
        points = []
        for v in vertices:
            if isinstance(v,str):
                if self.terminal(v)[0] != net:
                    raise ValueError(f'Net mismatch at {v}')
                v = self.xy(v)
            x,y = v
            if not (isfinite(x) and isfinite(y)):
                raise ValueError('Invalid vertex')
            if points:
                a,b = points[-1]
                dx,dy = abs(x-a),abs(y-b)
                if hypot(dx,dy)<1.e-6:
                    continue
                if min(dx,dy,abs(dx-dy))>1.e-5:
                    raise ValueError(f'Non-octilinear segment on {net}: {(a,b)} -> {v}')
            points.append((x,y))
        if len(points)<2:
            raise ValueError('Empty path')
        self.lines.append((net,width,LineString(points)))
        for (x,y),(a,b) in zip(points,points[1:]):
            self.tracks.append(dict(net=net,layer='F.Cu',x1=x,y1=y,x2=a,y2=b,width_mm=width,locked=True))

    def collisions(self, gap=.15):
        """Geometric precheck only. Native KiCad rules remain authoritative."""
        hits=[]
        for i,(net,w,line) in enumerate(self.lines):
            if not box(*self.bounds).covers(line.buffer(w/2+gap)):
                hits.append((net,'edge'))
            for n,v,l in self.lines[:i]:
                if n!=net and line.distance(l)<(w+v)/2+gap-1.e-6:
                    hits.append((net,n))
        return hits

    def envelopes(self, clearance=.22, step=.55):
        """Conservative boxes over copper, splitting diagonal spans into small steps."""
        if not isfinite(clearance) or clearance<0 or not isfinite(step) or step<=0:
            raise ValueError('Invalid envelope parameters')
        regions=[]
        for t in self.tracks:
            x,y = t['x1'],t['y1']
            dx,dy = t['x2']-x,t['y2']-y
            n=max(1,ceil(min(abs(dx),abs(dy))/step))
            e = clearance + t['width_mm']/2
            for i in range(n):
                a,b = x+dx*i/n,y+dy*i/n
                c,d = x+dx*(i+1)/n,y+dy*(i+1)/n
                regions.append([min(a,c)-e,min(b,d)-e,max(a,c)+e,max(b,d)+e])
        return regions

    def pad_conflicts(self,rich,poses,gap=.15):
        """Check trace edges against foreign pad bounds before native DRC."""
        from .pcbnew_ops import rotate_local_xy
        from shapely.strtree import STRtree
        lines = [entry[2] for entry in self.lines]
        tree=STRtree(lines)
        result=[]
        if not lines:
            return []
        from shapely import bounds as get_bounds
        import numpy as np
        envelope = get_bounds(lines)
        l,t=np.min(envelope[:,:2],axis=0)-1.
        right,bottom=np.max(envelope[:,2:],axis=0)+1.
        for fp in rich['footprints']:
            r=fp['ref']
            if r not in poses:
                continue
            x,y,a=poses[r][:3]
            for p in fp['pads']:
                if len(poses[r])>3 and poses[r][3]=='B.Cu' and p['is_smd']:
                    continue
                u,v=rotate_local_xy(p['lx'],p['ly'],a)
                w,h=(p["h"],p["w"]) if (a-fp["rot_deg"]) % 180 else (p["w"],p["h"])
                if x+u+w/2 < l or x+u-w/2>right or y+v+h/2<t or y+v-h/2>bottom:
                    continue
                pad=box(x+u-w/2,y+v-h/2,x+u+w/2,y+v+h/2)
                for i in tree.query(pad,predicate="dwithin",distance=1.):
                    n,width,line=self.lines[i]
                    if n==p['net']:
                        continue
                    d=pad.distance(line)-width/2
                    if d<gap-1.e-6:
                        result.append((r+'.'+p['num'],n,round(d,4)))
        return sorted(result)
