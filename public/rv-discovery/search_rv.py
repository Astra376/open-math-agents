#!/usr/bin/env python3
"""Search the California Legacy Survey queue with time-ordered independent assessment."""
import argparse
import csv
import hashlib
import io
import json
import math
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

import numpy as np

HERE = Path(__file__).resolve().parent


def sha(b): return hashlib.sha256(b).hexdigest()


def design(t, g, w, known, trend, origin, span):
    cols = [(g == tag).astype(float) for tag in sorted(set(g))]
    u = t - origin
    if trend: cols.append(u / span)
    for m in known:
        p = m['period_days']
        if m.get('basis') == 'eccentric':
            e = m['eccentricity']
            M = np.remainder(2*np.pi*(t - m['periastron_jd'])/p, 2*np.pi)
            E = M.copy()
            for _ in range(20):
                step = (E - e*np.sin(E) - M)/(1-e*np.cos(E)); E -= step
                if np.max(np.abs(step)) < 1e-12: break
            if np.max(np.abs(E-e*np.sin(E)-M)) > 1e-8: raise ValueError("Kepler equation did not converge.")
            true = np.arctan2(np.sqrt(1-e*e)*np.sin(E), np.cos(E)-e)
            omega = np.deg2rad(m['omega_deg'])
            cols.append(np.cos(true + omega) + e*np.cos(omega))
        else:
            for k in range(1, m.get('harmonics', 2)+1):
                cols.extend([np.cos(2*np.pi*k*u/p), np.sin(2*np.pi*k*u/p)])
    return np.column_stack(cols)


def fit(y, x):
    coeff, _, rank, _ = np.linalg.lstsq(x,y,rcond=1e-10)
    if rank != x.shape[1]:raise ValueError("Nuisance model is rank deficient in the search epochs.")
    return coeff


def analyse(t, y, dy, g, known, pmin=2., pmax=None, trend=True, hold=.25, samples=6):
    if not all(np.all(np.isfinite(v)) for v in (t,y,dy)) or np.min(dy) <= 0:
        raise ValueError("Nonfinite radial velocity data or nonpositive uncertainties.")
    nights,counts=np.unique(np.floor(t),return_counts=True)
    cumul=np.cumsum(counts)
    choices=np.flatnonzero((cumul>=20)&(len(t)-cumul>=12)&(np.arange(len(nights))>=5)&(np.arange(len(nights))<len(nights)-3))
    if not len(choices):raise ValueError("Insufficient nights or measurements in discovery and holdout observations.")
    usual=np.searchsorted(nights,np.quantile(nights,1-hold),side="right")-1
    cutoff=nights[choices[np.argmin(np.abs(choices-usual))]]
    train=np.floor(t)<=cutoff
    if pmax is None:
        pmax=float(np.ptp(t[train]))/2
    if not (0 < pmin < pmax and 0 < hold < .5 and 2 <= samples <= 32):
        raise ValueError("Check period, grid density and holdout values.")
    td, yd, sd, gd = t[train], y[train], dy[train], g[train]
    origin, span = float(td.min()), float(np.ptp(td))
    if pmax > span/2:raise ValueError("Maximum period exceeds half of training span.")
    x=design(td,gd,sd,known,trend,origin,span)/sd[:,None]
    yw=yd/sd
    base=fit(yw,x); residual=yw-x@base
    q,_=np.linalg.qr(x,mode='reduced')
    null=float(residual@residual)
    if null==0:raise ValueError("Zero residual in discovery set.")
    n=max(3,math.ceil((1/pmin-1/pmax)*span*samples)+1)
    if n>250000:raise ValueError("More than 250,000 frequencies. Narrow the period window.")
    freqs=np.linspace(1/pmax,1/pmin,n)
    times=2*np.pi*(td-origin); sqrt_w=1/sd
    def powers(f):
        phase=f[:,None]*times
        c=np.cos(phase)*sqrt_w; s=np.sin(phase)*sqrt_w
        a=c@q; b=s@q
        cc=np.einsum("ij,ij->i",c,c)-np.einsum("ij,ij->i",a,a)
        ss=np.einsum("ij,ij->i",s,s)-np.einsum("ij,ij->i",b,b)
        cs=np.einsum("ij,ij->i",c,s)-np.einsum("ij,ij->i",a,b)
        cy=c@residual;sy=s@residual
        det=cc*ss-cs**2; good=(det>1e-9*cc*ss)&(det>0)&(cc>0)&(ss>0)
        for planet in known:
            for k in [1,2,3]:good &= abs(f-k/planet["period_days"])>1/span
        power=np.full(len(f),-np.inf)
        power[good]=(ss[good]*cy[good]**2+cc[good]*sy[good]**2-2*cs[good]*cy[good]*sy[good])/det[good]
        return power
    score=np.concatenate([powers(freqs[i:i+128]) for i in range(0,n,128)])
    if not np.isfinite(score).any():raise ValueError("No identifiable trial periods outside known harmonics.")
    peak=int(np.argmax(score));f0=freqs[peak];step=freqs[1]-freqs[0]
    for _ in range(3):
        grid=np.linspace(max(freqs[0],f0-step),min(freqs[-1],f0+step),33)
        f0=grid[np.argmax(powers(grid))];step=grid[1]-grid[0]
    period=float(1/f0)
    def wave(t_):
        phi=2*np.pi*f0*(t_-origin)
        return np.column_stack((np.cos(phi),np.sin(phi)))
    b=fit(yw,np.column_stack((x,wave(td)/sd[:,None])))
    amp=float(np.hypot(*b[-2:]));hold_mask=~train
    # Transfer nuisance slopes and published-orbit shapes from training. Re-estimate
    # only each instrument's nuisance zero point on the held-out data, identically
    # for both predictions, allowing instruments unique to the holdout.
    ht,hy,he,hg=t[hold_mask],y[hold_mask],dy[hold_mask],g[hold_mask]
    hx=design(ht,hg,he,known,trend,origin,span)[:,len(np.unique(hg)):]
    n_groups=len(np.unique(gd))
    hold_wave=wave(ht)@b[-2:]
    hnull=hy-hx@base[n_groups:]
    hsig=hy-hx@b[n_groups:-2]-hold_wave
    for tag in np.unique(hg):
        m=hg==tag;w=1/he[m]**2
        hnull[m]-=np.average(hnull[m],weights=w);hsig[m]-=np.average(hsig[m],weights=w)
    hnull2=float(np.sum((hnull/he)**2));hsig2=float(np.sum((hsig/he)**2))
    trialmask=np.isfinite(score)
    peaks=np.flatnonzero((score[1:-1]>=score[:-2])&(score[1:-1]>score[2:])&trialmask[1:-1])+1
    rivals=[]
    for ix in peaks[np.argsort(score[peaks])[::-1]]:
        if abs(freqs[ix]-f0)<2/span or any(abs(freqs[ix]-1/r["period_days"])<2/span for r in rivals):continue
        rivals.append({"period_days":float(1/freqs[ix]),"fraction_null_chi2_reduced":float(score[ix]/null)})
        if len(rivals)>=4:break
    return {"period_days":period,"semi_amplitude_ms":amp,"baseline_days":float(np.ptp(t)),
            "observing_history":{"first_bjd":float(np.min(t)),"last_bjd":float(np.max(t)),"measurements":len(t),"distinct_observing_nights":len(nights),"scope":"All supplied epochs. Time gaps are not continuous coverage."},
            "training":{"first_bjd":float(np.min(td)),"last_bjd":float(np.max(td)),"rows":int(sum(train)),"distinct_nights":len(set(np.floor(td))),"span_days":span,
            "phase_origin_bjd":origin,"cos_ms":float(b[-2]),"sin_ms":float(b[-1]),"frequency_trials":n,
            "period_window_days":[pmin,pmax],"samples_per_inverse_baseline":samples,
            "fraction_null_chi2_reduced":float(powers(np.asarray([f0]))[0]/null),"other_peak_periods":rivals},
            "held_out":{"rows":int(sum(hold_mask)),"distinct_nights":len(set(np.floor(ht))),
            "start_bjd":float(ht.min()),"end_bjd":float(ht.max()),"null_chi2":hnull2,
            "frozen_signal_chi2":hsig2,"delta_chi2_in_favour":hnull2-hsig2,
            "prediction":"Period, sine, cosine, trends and nuisance orbits frozen; per-instrument intercepts refitted separately in both holdout models."}}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--target',required=True,help='Queue target ID or catalogue name')
    p.add_argument('--root',type=Path,default=HERE)
    p.add_argument('--base-url',help='Public URL for this complete rv-discovery directory, including the data subdirectory')
    p.add_argument('--live',action='store_true',help='Fetch original star query; raw response hash can change when VizieR regenerates the header')
    p.add_argument('--known-period',action='append',type=float,default=[],help='Additional positive period (days) to fit with two harmonics')
    p.add_argument('--min-period',type=float,default=2.);p.add_argument('--max-period',type=float,help='Upper trial period in days (default: half the actual training baseline)')
    p.add_argument('--output',type=Path);args=p.parse_args()
    entries=json.loads((args.root/'targets.json').read_text())
    row=next((r for r in entries if args.target.casefold() in {r['id'].casefold(),r['catalog_id'].casefold()}),None)
    if not row:p.error('Unknown target ID or name.')
    if any(not np.isfinite(x) or x<=0 for x in args.known_period):p.error('Known periods must be finite positive days.')
    csv_bytes=(args.root/row['csv_path']).read_bytes()
    if sha(csv_bytes)!=row['csv_sha256']:p.error('Snapshot data digest mismatch.')
    if args.live:
        from build_queue import parse
        original=urlopen(row['data_url'],timeout=60).read()
        raw=parse(original)
        if not raw or {r['CPS'] for r in raw}!={row['cps']}:p.error('The online target identity differs from the queue.')
        table=[(float(r['BJD']),float(r['RVel']),float(r['e_RVel']),r['Inst']) for r in raw]
        data_url=row['data_url'];digest=sha(original)
    else:
        if not args.base_url:p.error('Supply --base-url for the exact hosted CSV or --live for the original public query.')
        if urlparse(args.base_url).scheme!='https':p.error('The snapshot base URL must use HTTPS.')
        rr=csv.DictReader(io.StringIO(csv_bytes.decode()))
        table=[(float(r['bjd']),float(r['rv_ms']),float(r['rv_err_ms']),r['instrument']) for r in rr]
        data_url=args.base_url.rstrip('/')+'/'+row['csv_path'];digest=sha(csv_bytes)
    t,y,dy,g=zip(*sorted(table));known=list(row.get('nuisance_planets',[]))
    known.extend({'period_days':float(k),'basis':'harmonic','harmonics':2,'source':'user-supplied'} for k in args.known_period)
    result=analyse(np.array(t),np.array(y),np.array(dy),np.array(g),known,args.min_period,args.max_period)
    delta=result['held_out']['delta_chi2_in_favour']
    report={'evidence_type':'radial_velocity','status':'screening_peak','target':row['catalog_id'],
            'data_url':data_url,'sha256':digest,'release_url':row['data_url'],'measurements':len(table),
            'instrument_codes':row['instruments'],'known_companion_models':known,'source_citation':'Rosenthal et al. (2021), Table 6, doi:10.3847/1538-4365/abe23c',
            'time_units':'Archive BJD, days. The source table gives no finer time-scale specification.',
            'velocity_units':'m/s','errors':'Published individual formal uncertainties in m/s, inverse-variance weights; no jitter fit.',
            'method':'Instrument-offset weighted residual periodogram with linear drift and a chronological fixed-waveform holdout',
            'summary':f"Additional sinusoid at {result['period_days']:.7g} d, K={result['semi_amplitude_ms']:.4g} m/s. Frozen prediction changes held-out chi-square by {delta:.3g} in its favour. Screening evidence only.",
            'software':{'numpy':np.__version__,'script_sha256':sha(Path(__file__).read_bytes())},**result}
    encoded=json.dumps(report,allow_nan=False,indent=2)+'\n'
    if args.output:args.output.write_text(encoded)
    else:print(encoded,end='')


if __name__=='__main__':main()
