import pymupdf, math, json, itertools, numpy as np

FT_PER_DEG_LAT = 364000.0

def runway_segments(page, min_len=20, min_ratio=8):
    """Long thin black filled shapes = runways. Returns list of (p0, p1, width) in PDF points (top-left origin)."""
    segs=[]
    for d in page.get_drawings():
        if d['type']!='f' or d.get('fill') is None: continue
        if max(d['fill'])>0.15: continue                     # black only
        pts=[]
        for it in d['items']:
            if it[0]=='l': pts += [it[1], it[2]]
            elif it[0]=='re': r=it[1]; pts += [r.tl, r.tr, r.br, r.bl]
            elif it[0]=='qu': q=it[1]; pts += [q.ul, q.ur, q.lr, q.ll]
            elif it[0]=='c': pts += [it[1], it[4]]
        if len(pts)<4: continue
        P=np.array([[p.x,p.y] for p in pts])
        c=P.mean(0); U,S,Vt=np.linalg.svd(P-c); ax=Vt[0]; nx=np.array([-ax[1],ax[0]])
        t=(P-c)@ax; n=(P-c)@nx
        L=t.max()-t.min(); W=n.max()-n.min()
        if L<min_len or W<=0.05 or L/W<min_ratio or W>12: continue
        segs.append((c+ax*t.min(), c+ax*t.max(), W))
    return merge(segs)

def merge(segs, ang_tol=1.5, off_tol=1.5, gap=6):
    """Join collinear pieces of the same runway (split by intersections)."""
    out=[]; used=[False]*len(segs)
    for i,(a,b,w) in enumerate(segs):
        if used[i]: continue
        used[i]=True; pts=[a,b]; ws=[w]
        d=(b-a)/np.linalg.norm(b-a)
        changed=True
        while changed:
            changed=False
            for j,(c2,d2,w2) in enumerate(segs):
                if used[j]: continue
                e=(d2-c2)/np.linalg.norm(d2-c2)
                if abs(abs(d@e)-1)>1-math.cos(math.radians(ang_tol)): continue
                nrm=np.array([-d[1],d[0]])
                if abs((c2-pts[0])@nrm)>off_tol or abs((d2-pts[0])@nrm)>off_tol: continue
                ts=[(p-pts[0])@d for p in pts]; lo,hi=min(ts),max(ts)
                t1,t2=sorted([(c2-pts[0])@d,(d2-pts[0])@d])
                if t1>hi+gap or t2<lo-gap: continue
                if abs(w2-np.mean(ws))>max(1.0,0.5*np.mean(ws)): continue
                used[j]=True; pts+= [c2,d2]; ws.append(w2); changed=True
        ts=[(p-pts[0])@d for p in pts]
        out.append((pts[0]+d*min(ts), pts[0]+d*max(ts), float(np.mean(ws))))
    return out

def local_ft(lat0, lon0, lat, lon):
    return np.array([(lon-lon0)*FT_PER_DEG_LAT*math.cos(math.radians(lat0)), -(lat-lat0)*FT_PER_DEG_LAT])  # x east, y south (like PDF)

def norm_ident(x):
    x=x.strip().upper()
    return x[1:] if len(x)>1 and x[0]=='0' else x

def label_points(page):
    out={}
    for w in page.get_text('words'):
        k=norm_ident(w[4])
        if 1<=len(k)<=3 and k[0].isdigit():
            out.setdefault(k,[]).append(np.array([(w[0]+w[2])/2,(w[1]+w[3])/2]))
    return out

def fit(ends_ll, segs, widths=None, labels=None):
    """ends_ll: list of (ident, lat, lon, pairid). Try every runway/segment pairing as a seed similarity,
    keep the one that puts the most runway ends on drawn segment ends, then least-squares refine."""
    lat0=np.mean([e[1] for e in ends_ll]); lon0=np.mean([e[2] for e in ends_ll])
    G=np.array([local_ft(lat0,lon0,e[1],e[2]) for e in ends_ll])           # ground ft
    segends=np.array([p for s in segs for p in (s[0],s[1])])
    pairs=[(i,i+1) for i in range(0,len(ends_ll),2)]
    best=None
    for (gi,gj) in pairs:
        g=G[gj]-G[gi]; lg=np.linalg.norm(g)
        for s in segs:
            for a,b in ((s[0],s[1]),(s[1],s[0])):
                v=b-a; lv=np.linalg.norm(v)
                k=lv/lg                                  # pt per ft
                ang=math.atan2(v[1],v[0])-math.atan2(g[1],g[0])
                rot=(math.degrees(ang)+180)%360-180
                if min(abs(rot),abs(abs(rot)-90))>4: continue   # charts are north up, or turned a quarter turn
                c,sn=math.cos(ang)*k, math.sin(ang)*k
                R=np.array([[c,-sn],[sn,c]])
                t=a-R@G[gi]
                P=(R@G.T).T+t
                D=np.linalg.norm(P[:,None,:]-segends[None,:,:],axis=2)
                d=D.min(1)/k                                                    # ft
                # drawn width x scale should be near the real runway width
                wbad=0.0
                if widths:
                    nearest=D.argmin(1)
                    for r,(i0,i1) in enumerate(pairs):
                        si=nearest[i0]//2
                        ratio=segs[si][2]/k/max(widths[r],30)
                        if not (0.4<=ratio<=3.0): wbad+=1
                # runway numbers printed near each end must sit by the right end
                agree=0
                if labels:
                    for (i0,i1) in pairs:
                        for me,other in ((i0,i1),(i1,i0)):
                            for q in labels.get(norm_ident(ends_ll[me][0]),[]):
                                dm=np.linalg.norm(q-P[me]); do=np.linalg.norm(q-P[other])
                                if min(dm,do)*1/k<1500: agree+= 1 if dm<do else -1
                score=(d<150).sum()-2*wbad+(1 if agree>0 else (-3 if agree<0 else 0)), -np.sqrt((np.minimum(d,150)**2).mean())
                if best is None or score>best[0]: best=(score,R,t,k)
    if best is None: return None
    # refine: similarity least squares on matched ends
    _,R,t,k=best
    P=(R@G.T).T+t
    idx=np.linalg.norm(P[:,None,:]-segends[None,:,:],axis=2).argmin(1)
    T=segends[idx]
    A=[];B=[]
    for (gx,gy),(px,py) in zip(G,T):
        A.append([gx,-gy,1,0]); B.append(px); A.append([gy,gx,0,1]); B.append(py)
    a,b,tx,ty=np.linalg.lstsq(np.array(A),np.array(B),rcond=None)[0]
    R=np.array([[a,-b],[b,a]]); t=np.array([tx,ty]); k=math.hypot(a,b)
    P=(R@G.T).T+t
    err=np.linalg.norm(P-T,axis=1)/k
    # PDF point -> lat/lon affine (inverse of the fit)
    Ri=np.linalg.inv(R)
    def ll(x,y):
        gx,gy=Ri@(np.array([x,y])-t)
        return lat0-gy/FT_PER_DEG_LAT, lon0+gx/(FT_PER_DEG_LAT*math.cos(math.radians(lat0)))
    o=ll(0,0); ex=ll(1,0); ey=ll(0,1)
    geo={"lat":[o[0],ex[0]-o[0],ey[0]-o[0]],"lon":[o[1],ex[1]-o[1],ey[1]-o[1]]}
    agree=0
    if labels:
        for (i0,i1) in pairs:
            for me,other in ((i0,i1),(i1,i0)):
                for q in labels.get(norm_ident(ends_ll[me][0]),[]):
                    dm=np.linalg.norm(q-P[me]); do=np.linalg.norm(q-P[other])
                    if min(dm,do)/k<1500: agree+= 1 if dm<do else -1
    wr=[]
    if widths:
        for r,(i0,i1) in enumerate(pairs):
            si=idx[i0]//2
            wr.append(round(segs[si][2]/k/max(widths[r],30),2))
    return {"err":[round(float(e),1) for e in err],"ftPerPt":round(1/k,2),"widthRatio":wr,"labels":agree,
            "rot":round((math.degrees(math.atan2(b,a))+180)%360-180,2),"geo":geo,
            "matchedUnique":len(set(idx.tolist()))==len(idx)}


def acceptable(res):
    """Only diagrams whose runways land on the surveyed ends are used for the LTDP overlay."""
    if not res: return False, "no fit"
    rot=abs(res["rot"]); rot=min(rot, abs(rot-90), abs(rot-180))
    if max(res["err"])>75: return False, f"runway end off by {max(res['err']):.0f} ft"
    if not res["matchedUnique"]: return False, "runway ends matched twice"
    if rot>3 or abs(abs(res["rot"])-180)<10: return False, f"turned {res['rot']} deg"
    if res.get("labels",0)<0: return False, "runway numbers sit at the wrong ends"
    if len(res["err"])==2 and abs(abs(res["rot"])-90)<10 and res.get("labels",0)<=0:
        return False, "one runway on a turned chart, and its numbers weren't found to confirm the ends"
    if not (5<=res["ftPerPt"]<=150): return False, f"scale {res['ftPerPt']} ft/pt"
    if any(not (0.4<=w<=3.0) for w in res.get("widthRatio",[])): return False, "runway widths don't match"
    return True, "ok"
