"""Create or find the standard.site publication and print its deployment key."""

import os

import httpx
from dotenv import load_dotenv

from standard_site import PUBLICATION_COLLECTION, PUBLICATION_URL, TID_PATTERN


def find_publication(client, did, configured_key):
    params = {"repo": did, "collection": PUBLICATION_COLLECTION, "limit": 100}
    matches = []
    legacy = None
    cursors = set()
    while True:
        response = client.get("/xrpc/com.atproto.repo.listRecords", params=params)
        response.raise_for_status()
        page = response.json()
        for entry in page["records"]:
            key = entry["uri"].rsplit("/", 1)[-1]
            value = entry["value"]
            if value.get("url") != PUBLICATION_URL:
                continue
            if key == "self":
                legacy = value
            elif TID_PATTERN.fullmatch(key):
                matches.append(key)
        cursor = page.get("cursor")
        if not cursor:
            break
        if cursor in cursors:
            raise SystemExit("The PDS returned a repeated publication list cursor.")
        cursors.add(cursor)
        params["cursor"] = cursor

    if configured_key:
        if configured_key not in matches:
            raise SystemExit("PUBLICATION_RKEY does not identify a timestamp-ID publication for atplan.io.")
        return configured_key
    if len(matches) > 1:
        raise SystemExit("Multiple publications match atplan.io. Set PUBLICATION_RKEY to the one to use.")
    if matches:
        return matches[0]

    record = legacy if legacy is not None else {
        "$type": PUBLICATION_COLLECTION,
        "url": PUBLICATION_URL,
        "name": "atplan",
    }
    response = client.post("/xrpc/com.atproto.repo.createRecord", json={
        "repo": did,
        "collection": PUBLICATION_COLLECTION,
        "record": record,
    })
    response.raise_for_status()
    key = response.json()["uri"].rsplit("/", 1)[-1]
    if not TID_PATTERN.fullmatch(key):
        raise SystemExit("The PDS did not return a valid publication timestamp ID.")
    return key


def main():
    load_dotenv()
    host, handle, password = (os.getenv(key) for key in ("PDS_HOST", "HANDLE", "APP_PASSWORD"))
    if not all((host, handle, password)):
        raise SystemExit("Set PDS_HOST, HANDLE, and APP_PASSWORD before running publication setup.")
    configured_key = os.getenv("PUBLICATION_RKEY")
    if configured_key == "self":
        configured_key = None

    with httpx.Client(base_url=host) as client:
        response = client.post("/xrpc/com.atproto.server.createSession",
                               json={"identifier": handle, "password": password})
        response.raise_for_status()
        session = response.json()
        client.headers["Authorization"] = f"Bearer {session['accessJwt']}"
        key = find_publication(client, session["did"], configured_key)
    print(f"PUBLICATION_RKEY={key}")


if __name__ == "__main__":
    main()
