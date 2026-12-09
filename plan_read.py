import sys
import httpx
from datetime import datetime, timezone

from identity import IdentityResolutionError, pds_get, resolve_handle

def format_timestamp(ts):
    try:
        ts = ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        dt = dt.astimezone(timezone.utc)
        return dt.strftime("%a %b %d %H:%M:%S UTC %Y")
    except Exception:
        return ts

if len(sys.argv) < 2:
    print("Usage: python3 plan_read.py <handle-or-did>")
    sys.exit(1)

target = sys.argv[1]

print(f"fingering {target}...\n")

try:
    did = resolve_handle(target, "https://bsky.social")
    response = pds_get(
        did, "com.atproto.repo.getRecord",
        params={"repo": did, "collection": "io.atplan.plan", "rkey": "self"}
    )
except (httpx.HTTPError, IdentityResolutionError) as error:
    sys.exit(str(error))

if response.status_code != 200:
    print(f"No .plan found for {target}")
    print(f"Status: {response.status_code}")
    print(f"Detail: {response.text}")
else:
    p = response.json().get("value", {})

    print(f"{'─' * 50}")
    if p.get('displayName'):
        print(f"  Name:    {p['displayName']}")
    print(f"  Handle:  {target}")
    if p.get('status'):
        print(f"  Status:  {p['status']}")
    if p.get('project'):
        print(f"  Project: {p['project']}")
    if p.get('url'):
        print(f"  URL:     {p['url']}")
    print(f"  Updated: {format_timestamp(p['updatedAt'])}")
    print(f"{'─' * 50}")
    print()
    print(p.get('text', ''))
    print()
