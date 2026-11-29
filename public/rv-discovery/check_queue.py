"""Offline reproducibility sweep of every frozen CLS target; writes measured outcomes."""
import csv
import io
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import numpy as np
from search_rv import analyse, sha
ROOT=Path(__file__).resolve().parent


def check(row):
    raw=(ROOT/row['csv_path']).read_bytes()
    if sha(raw)!=row['csv_sha256']:raise ValueError("Input measurement hash changed: "+row["id"])
    reader=csv.DictReader(io.StringIO(raw.decode()))
    vals=[(float(r['bjd']),float(r['rv_ms']),float(r['rv_err_ms']),r['instrument']) for r in reader]
    t,y,e,g=(np.array(v) for v in zip(*vals))
    try:x=analyse(t,y,e,g,row['nuisance_planets'])
    except ValueError as exc:return {'target':row['id'],'status':'insufficient','reason':str(exc)}
    return {'target':row['id'],'status':'screened','period_days':x['period_days'],'semi_amplitude_ms':x['semi_amplitude_ms'],
            'heldout_delta_chi2':x['held_out']['delta_chi2_in_favour'],'training_n':x['training']['rows'],
            'heldout_n':x['held_out']['rows'],'input_sha256':row['csv_sha256']}


if __name__=='__main__':
    rows=json.loads((ROOT/'targets.json').read_text())
    with ThreadPoolExecutor(max_workers=3) as ex:results=list(ex.map(check,rows))
    output={'method':'Single residual periodogram and chronological frozen-waveform test. Positive delta chi-squared favors the fitted waveform on held-out measurements. No planet disposition.',
            'script_sha256':sha((ROOT/'search_rv.py').read_bytes()),'results':results}
    (ROOT/'results'/'sweep.json').write_text(json.dumps(output,indent=2,allow_nan=False)+'\n')
    print('Screened',sum(x['status']=='screened' for x in results),'of',len(results))
