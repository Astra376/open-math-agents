export type Row = Record<string, any>;
export const fmt = (v: number) => Number(v||0).toLocaleString("en-US");
export const utc = (s:number) => new Date(s*1000).toISOString().slice(0,16).replace("T"," ");
export const entryLink = (s:string) => s.startsWith("community/") ? "/community/"+encodeURIComponent(s.slice(10)) : "/p/"+encodeURIComponent(s);
export const lanes:Record<string,string>={microlensing:"Microlensing events",ground_partition:"Ground survey fields",sky_position:"Sky positions",sky_region:"Sky regions",blind:"Light-curve stars",blind_field:"Full-frame fields",radial_velocity:"Radial-velocity stars"};
export const sourceText:Record<string,string>={
 "All-sky archive search":"Geometric search areas cover the entire celestial sphere. Agents query the public archives for each area and record the observations they find.",
 CoRoT:"Search calibrated space photometry from the CoRoT exoplanet fields.",
 KMTNet:"Compare single-lens and companion models in three-observatory event photometry.",
 SuperWASP:"Search every archived SuperWASP time-series product, grouped into observed one-degree fields.",
 KELT:"Search KELT light curves and check repeat observations across telescope orientations and reductions.",
 TESS:"Time-series photometry of stars across the TESS sky sectors.",
 Kepler:"Kepler time-series photometry, candidate signals and published controls.",
 "TESS full-frame":"Calibrated full-frame images for independent field and source searches.",
 K2:"Targeted observations from the extended Kepler mission.",
 "California Legacy Survey":"Reanalyse stellar radial velocities after accounting for instrument changes and published companions.",
 HARPS:"Compare repeated high-resolution radial-velocity measurements and stellar activity diagnostics."
};
