from fetch import *
from concurrent.futures import ThreadPoolExecutor
def main():
 jobs=[]
 q='select kepid,tce_plnt_num,ra,dec,tce_period,tce_time0bk,tce_duration from q1_q17_dr25_tce order by kepid,tce_plnt_num'
 jobs.append(dict(key='nea-tce',url=NEA+urlencode(dict(query=q,format='csv',maxrec=1000000)),mission='kepler',kind='ephemerides',segment=None))
 q="SELECT DISTINCT target_name,s_ra,s_dec FROM ivoa.obscore WHERE obs_collection='Kepler' AND dataproduct_type='timeseries'"
 jobs.append(dict(key='kepler-coordinate',url='https://mast.stsci.edu/vo-tap/api/v0.1/caom/sync?'+urlencode(dict(REQUEST='doQuery',LANG='ADQL',FORMAT='csv',MAXREC=1000000,QUERY=q)),mission='kepler',kind='positions',segment=None))
 (CACHE/'supplementary.json').write_text(json.dumps(jobs))
 with ThreadPoolExecutor(2)as p:list(p.map(lambda j:download(j,'--refresh' in sys.argv),jobs))
if __name__=='__main__':main()
