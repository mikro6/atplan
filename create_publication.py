"""One-time setup: create the site.standard.publication record for atplan.io.

Run once with `python3 create_publication.py`. Requires APP_PASSWORD in .env
(a Bluesky app password for the HANDLE account) — not needed afterward.
"""
import os
import httpx
from dotenv import load_dotenv

load_dotenv()

PDS_HOST = os.getenv("PDS_HOST")
HANDLE = os.getenv("HANDLE")
APP_PASSWORD = os.getenv("APP_PASSWORD")

if not APP_PASSWORD:
    raise SystemExit("Set APP_PASSWORD in .env (a Bluesky app password) to run this one-time setup.")

session = httpx.post(f"{PDS_HOST}/xrpc/com.atproto.server.createSession",
                      json={"identifier": HANDLE, "password": APP_PASSWORD}).json()

resp = httpx.post(f"{PDS_HOST}/xrpc/com.atproto.repo.putRecord",
    headers={"Authorization": f"Bearer {session['accessJwt']}"},
    json={
        "repo": session["did"],
        "collection": "site.standard.publication",
        "rkey": "self",
        "record": {
            "$type": "site.standard.publication",
            "url": "https://atplan.io",
            "name": "atplan",
        },
    })
resp.raise_for_status()
print(f"Created at://{session['did']}/site.standard.publication/self")
