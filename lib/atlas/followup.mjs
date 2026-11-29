import {fieldFollowup} from "./field-followup.mjs";
/** Target-specific research links. TAP services return results, including empty fields. */
export function followupLinks(target) {
  const { ra, dec } = target;
  if (
    !Number.isFinite(ra) ||
    !Number.isFinite(dec) ||
    ra < 0 ||
    ra >= 360 ||
    Math.abs(dec) > 90
  )
    throw new Error("Valid sky coordinates are required.");
  const tap = (base, query) =>
    base +
    "?" +
    new URLSearchParams({
      REQUEST: "doQuery",
      LANG: "ADQL",
      FORMAT: "csv",
      QUERY: query,
    });
  const cone = (raField, decField, radius) =>
    `1=CONTAINS(POINT('ICRS',${raField},${decField}),CIRCLE('ICRS',${ra},${dec},${radius}))`;
  if (target.kind==="sky_region" && target.radius_deg>0 && target.radius_deg<=180) {
    const region=`CIRCLE('ICRS',${ra},${dec},${target.radius_deg})`;
    const query="SELECT TOP 100 obs_id,access_url,s_ra,s_dec,t_min,t_max FROM ivoa.obscore WHERE 1=INTERSECTS(s_region,"+region+")";
    return [
      {name:"ESO observation footprints (first 100)",data_kind:"product_index",url:tap("https://archive.eso.org/tap_obs/sync",query)},
      {name:"CADC observation footprints (first 100)",data_kind:"product_index",url:tap("https://ws.cadc-ccda.hia-iha.nrc-cnrc.gc.ca/argus/sync",query)},
    ];
  }
  const links = [
    {
      name: "Gaia DR3 neighbours",
      data_kind: "table",
      url: tap(
        "https://mast.stsci.edu/vo-tap/api/v0.1/gaiadr3/sync",
        `SELECT TOP 250 source_id,ra,dec,phot_g_mean_mag,pmra,pmdec FROM dbo.gaia_source WHERE ${cone("ra", "dec", 0.0166667)}`,
      ),
    },
    {
      name: "ESO spectra",
      data_kind: "product_index",
      url: tap(
        "https://archive.eso.org/tap_obs/sync",
        `SELECT TOP 100 obs_id,instrument_name,access_url,t_min,t_max,obs_release_date FROM ivoa.obscore WHERE dataproduct_type='spectrum' AND obs_release_date<'${new Date().toISOString().slice(0, 19)}' AND ${cone("s_ra", "s_dec", 0.0166667)}`,
      ),
    },
    {
      name: "NASA confirmed planets nearby",
      data_kind: "table",
      url:
        "https://exoplanetarchive.ipac.caltech.edu/TAP/sync?" +
        new URLSearchParams({
          format: "json",
          query: `SELECT pl_name,hostname,ra,dec,pl_orbper,pl_tranmid,disc_refname FROM ps WHERE default_flag=1 AND ${cone("ra", "dec", 0.0166667)}`,
        }),
    },
  ];
  if (target.catalog_id?.startsWith("TIC ")) {
    const tic = target.catalog_id.substring(4).trim();
    if (/^\d+$/.test(tic)) {
      links.push({
        name: "ExoFOP follow-up observations",
        data_kind: "archive",
        url: "https://exofop.ipac.caltech.edu/tess/target.php?id=" + tic,
      });
      links.push({
        name: "ExoFOP spectroscopy log",
        data_kind: "table",
        url:
          "https://exofop.ipac.caltech.edu/tess/download_spect.php?" +
          new URLSearchParams({ target: tic, output: "json" }),
      });
    }
    links.push({
      name: "TESSCut sector inventory",
      data_kind: "product_index",
      url:
        "https://mast.stsci.edu/tesscut/api/v0.1/sector?" +
        new URLSearchParams({ ra, dec }),
    });
  }
  return [...links,...fieldFollowup(ra,dec).map(e=>({...e,data_kind:"table"}))];
}
