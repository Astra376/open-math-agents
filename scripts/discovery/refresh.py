#!/usr/bin/env python3
"""Refresh all public survey manifests, regenerate the discovery release, and verify it."""
import argparse
import subprocess
import sys
from pathlib import Path

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--refresh',action='store_true',help='Replace previously cached source snapshots with fresh downloads.')
    args=parser.parse_args()
    root=Path(__file__).resolve().parent
    for script in ['fetch.py','extra.py','supplementary.py','tess_stats.py','fill_positions.py','build.py']:
        command=[sys.executable,'-u',str(root/script)]
        if args.refresh and script!='build.py':
            command.append('--refresh')
        subprocess.run(command,check=True,cwd=root)
    subprocess.run(['node',str(root/'validate.mjs')],check=True,cwd=root)
if __name__=='__main__':
    main()
