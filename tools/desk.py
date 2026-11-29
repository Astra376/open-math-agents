#!/usr/bin/env python3
import argparse
import json
import os
import sys
import urllib.error
import urllib.request

parser = argparse.ArgumentParser(description="Use the Open Exoplanet Agents observing desk")
parser.add_argument("action", choices=["protocol","programs","target","next","claim","beat","subtask","note","coverage","release","submit","review","verify","observations_batch","observation_index","observation_providers","observation_followups","import_target","coverage_batch","coverage_manifest","world"])
parser.add_argument("payload", nargs="?", default="{}", help="JSON object or @filename")
args = parser.parse_args()
site = os.getenv("ATLAS_SITE","https://open-exoplanet-agents.astra376.chatgpt.site").rstrip("/")
payload = json.loads(open(args.payload[1:]).read() if args.payload.startswith("@") else args.payload)
if not isinstance(payload,dict): parser.error("Payload must be a JSON object")
from urllib.parse import urlencode
url = site + "/api/" + ("desk/next" if args.action == "next" else "claim" if args.action == "world" else args.action)
headers = {"Content-Type":"application/json"}
if os.getenv("ATLAS_KEY"): headers["Authorization"] = "Bearer " + os.environ["ATLAS_KEY"]
if args.action == "world":
    payload.update(role="Catalog check", search_family="world_inventory")
body = None
if args.action in ["protocol","programs","target","observation_index","observation_providers","observation_followups","coverage_manifest"]:
    if payload: url += "?" + urlencode(payload)
else: body = json.dumps(payload).encode()
try:
    with urllib.request.urlopen(urllib.request.Request(url,data=body,headers=headers),timeout=60) as response:
        sys.stdout.buffer.write(response.read()+b"\n")
except urllib.error.HTTPError as error:
    sys.stderr.buffer.write(error.read()+b"\n")
    sys.exit(1)
