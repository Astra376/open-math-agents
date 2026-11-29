"""Build the CLS queue from VizieR release tables and NASA's dated PS snapshot."""
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
import argparse
import csv
import gzip
import hashlib
import io
import json
import re
import numpy as np

ROOT = Path(__file__).resolve().parent
ENDPOINT = "https://vizier.cfa.harvard.edu/viz-bin/asu-tsv"
NASA = "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?" + urlencode({"query":"select pl_name,hostname,tic_id,ra,dec,pl_orbper,pl_orbeccen,pl_orbtper,pl_orblper from ps where default_flag=1 order by pl_name","format":"csv"})
BIB = "https://doi.org/10.3847/1538-4365/abe23c"


def query(number, target=None):
    params = {"-source": f"J/ApJS/255/8/table{number}", "-out.max": "unlimited", "-out.all": ""}
    if target: params["CPS"] = target
    return ENDPOINT + "?" + urlencode(params)


def parse(source):
    lines = [s for s in source.decode().splitlines() if s.strip() and not s.startswith("#")]
    if len(lines) < 3: raise ValueError("Missing VizieR measurement rows.")
    return [{k: v.strip() for k,v in row.items()} for row in csv.DictReader([lines[0], *lines[3:]],delimiter="\t")]


def sha(source): return hashlib.sha256(source).hexdigest()
def compact(s): return re.sub("[^A-Z0-9]", "", s.upper())
def coordinates(ra, dec):
    a, d = np.deg2rad(ra), np.deg2rad(dec)
    return np.stack([np.cos(d)*np.cos(a),np.cos(d)*np.sin(a),np.sin(d)],axis=-1)


def main():
    p=argparse.ArgumentParser();p.add_argument("--cache",type=Path,required=True)
    p.add_argument("--nasa-csv",type=Path,help="Existing decompressed CSV or .csv.gz")
    p.add_argument("--nasa-url",default=NASA,help="Recorded origin URL of the supplied NASA snapshot")
    p.add_argument("--count",type=int,help="Optional maximum row count for a smaller export")
    args=p.parse_args()
    args.cache.mkdir(parents=True,exist_ok=True)
    out=ROOT/"data";out.mkdir(exist_ok=True)
    by_table={};sources=[]
    for n in [2,4,5,6]:
        path=args.cache/f"table{n}.tsv";url=query(n)
        if not path.exists(): path.write_bytes(urlopen(url,timeout=90).read())
        raw=path.read_bytes();by_table[n]=parse(raw)
        sources.append({"url":url,"sha256":sha(raw),"data_rows":len(by_table[n])})
    if args.nasa_csv:
        raw=args.nasa_csv.read_bytes()
        if raw.startswith(b"\x1f\x8b"):raw=gzip.decompress(raw)
    else: raw=urlopen(args.nasa_url,timeout=80).read()
    planets=list(csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))))
    sources.append({"url":args.nasa_url,"sha256":sha(raw),"data_rows":len(planets)})
    with_coords=[x for x in planets if x['ra'] and x['dec']]
    sky=coordinates(*zip(*[(float(x['ra']),float(x['dec'])) for x in with_coords]))
    binaries={compact(r[k]) for r in by_table[4] for k in ("CPS","Name","SimbadName")}
    trends={r["CPS"] for r in by_table[5]}
    series={}
    for r in by_table[6]:
        series.setdefault(r["CPS"],[]).append(r)
    targets=[]; excluded={}
    def skip(reason): excluded[reason]=excluded.get(reason,0)+1
    for s in by_table[2]:
        name, cps=s["SimbadName"],s["CPS"]
        if not name or not s["_RA"] or not s["_DE"]:skip("missing named or positioned host");continue
        if compact(name) in binaries or compact(cps) in binaries:skip("published binary or substellar companion");continue
        if cps in trends:skip("published unresolved long-term trend");continue
        ra,dec=float(s["_RA"]),float(s["_DE"]);unit=coordinates(ra,dec)
        dist=np.linalg.norm(sky-unit,axis=1)
        close=dist <= 2*np.sin(np.deg2rad(3/3600)/2)
        within60=dist <= 2*np.sin(np.deg2rad(60/3600)/2)
        matched={r["pl_name"]:r for r in planets if compact(r["hostname"])==compact(name)}
        for i in np.flatnonzero(close):matched[with_coords[i]['pl_name']]=with_coords[i]
        unresolved=[with_coords[i]['pl_name'] for i in np.flatnonzero(within60) if with_coords[i]['pl_name'] not in matched]
        if unresolved or len({compact(r["hostname"]) for r in matched.values()})>1:
            skip("ambiguous nearby archive host");continue
        rv=series.get(cps,[]);t=[float(r["BJD"]) for r in rv if r["BJD"]]
        min_obs = 45 if matched else 100
        if len(t)<min_obs or len(t)!=len(rv):skip("insufficient sampling for selected lane");continue
        baseline=max(t)-min(t);inst={r["Inst"] for r in rv}
        if baseline<(2 if matched else 4)*365.25 or (not matched and len(inst)<2):skip("insufficient time baseline or instrument coverage");continue
        if int(s["Npl"])>len(matched):skip("published catalogue entries lacking matched current ephemerides");continue
        nuisances=[]
        for pv in matched.values():
            if not pv.get("pl_orbper"):break
            period=float(pv["pl_orbper"])
            if period<=0 or period*1.5>baseline:break
            e=float(pv.get("pl_orbeccen") or 0.)
            tp=float(pv.get("pl_orbtper") or 0.)
            w=pv.get("pl_orblper")
            mod={"planet":pv["pl_name"],"period_days":period,"source":"NASA PS default parameter set"}
            if e>0.05 and e<1 and 2000000<tp<3000000 and w:
                mod.update(basis="eccentric",eccentricity=e,periastron_jd=tp,omega_deg=float(w))
            elif e<=0.25:
                mod.update(basis="harmonic",harmonics=2,eccentricity_reported=pv.get("pl_orbeccen") or None)
            else:
                break
            nuisances.append(mod)
        if len(nuisances)!=len(matched):skip("unusable or long companion ephemeris");continue
        lane="known_companion_residual" if nuisances else "no_catalogued_companion"
        targets.append((lane,len(rv),baseline,cps,name,ra,dec,rv,sorted(inst),nuisances))
    targets.sort(key=lambda k:(k[0]!="no_catalogued_companion",-k[1],-k[2],k[3]))
    records=[]
    for rank,(lane,n,span,cps,name,ra,dec,rows,inst,nuisances) in enumerate(targets[:args.count],1):
        slug="cls-"+re.sub(r"[^a-z0-9]+","-",cps.lower()).strip("-")
        data=io.StringIO(newline="");keys=["bjd","rv_ms","rv_err_ms","instrument","observation_id","s_index"]
        writer=csv.writer(data,lineterminator="\n");writer.writerow(keys)
        for r in sorted(rows,key=lambda r:(float(r["BJD"]),r["ObID"])):
            writer.writerow([r["BJD"],r["RVel"],r["e_RVel"],r["Inst"],r["ObID"],r["SVal"]])
        yr=data.getvalue().encode(); (out/(slug+".csv")).write_bytes(yr)
        records.append({"id":slug,"mission":"California Legacy Survey","catalog_id":name,"name":name,
            "kind":"blind","disposition":"Published radial velocities; additional-signal search",
            "ra":ra,"dec":dec,"source_url":query(2,cps),"data_url":query(6,cps),"period_days":None,
            "evidence_type":"radial_velocity","priority_rank":rank,"rv_measurements":n,"baseline_days":round(span,4),
            "instruments":inst,"cps":cps,"csv_path":"data/"+slug+".csv","csv_sha256":sha(yr),
            "queue_lane":lane,"nuisance_planets":nuisances,"known_periods_days":[m["period_days"] for m in nuisances],
            "selection":("Zero CLS planet-catalog entries; no CLS binary/trend or NASA PS name/60 arcsecond match in input snapshot." if not nuisances else "Published companions supplied for joint nuisance fitting; no tabulated unresolved trend or binary.")})
    if not records:raise ValueError("Empty queue. Check the release inputs.")
    (ROOT/"targets.json").write_text(json.dumps(records,indent=2)+"\n")
    (ROOT/"sources.json").write_text(json.dumps({"citation":BIB,"inputs":sources,"queue_length":len(records),"eligible_pool":len(targets),"survey_stars":len(by_table[2]),"excluded_by_first_rule":excluded,"lane_counts":{k:sum(r["queue_lane"]==k for r in records) for k in ["known_companion_residual","no_catalogued_companion"]}},indent=2)+"\n")
    print("Selected",len(records),"from",len(targets),"eligible stars")


if __name__=="__main__":main()
