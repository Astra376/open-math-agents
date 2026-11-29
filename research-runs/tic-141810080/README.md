# Alpha Mensae archive checkpoint

This compressed SQLite checkpoint preserves 28,371 original archive metadata rows and the last recorded search position for each of 154 registered TAP services. The cone is centered at ICRS 92.5636°, −74.7546° with a radius of 5 arcseconds and no observing-date limits. The archive returned field overlaps, repeated reductions and ancillary products. A stellar association requires separate evidence. The ascending row count reflects later pages acquired after the site's published photometry and archive snapshots.

The database passed SQLite's integrity check. Its transient worker locks have been cleared. SHA-256 of the compressed file is `a5a32da59e496fb0df9c3076a69dd888759bf8918e5c3c2c507fc9dd69682b02`.

From the repository root, restore it into a new cache directory and continue the same query. The commands below use the Python science environment from the agent installation instructions.

```bash
python -c 'import hashlib,lzma,pathlib; p=pathlib.Path("research-runs/tic-141810080/vo-registry.sqlite3.xz"); b=p.read_bytes(); assert hashlib.sha256(b).hexdigest()=="a5a32da59e496fb0df9c3076a69dd888759bf8918e5c3c2c507fc9dd69682b02"; d=pathlib.Path("alpha-men-cache"); d.mkdir(exist_ok=True); f=(d/"vo-registry.sqlite3").open("xb"); f.write(lzma.decompress(b)); f.close()'
python public/science/vo_registry.py --ra 92.5636 --dec -74.7546 --radius-arcsec 5 --cache alpha-men-cache --output alpha-men-next.json
```

The restored database is also readable offline. The observation table contains the original JSON record in the body column. The service table holds the pagination state and any archive errors.
