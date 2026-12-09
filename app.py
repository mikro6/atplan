import os
import socket
from ipaddress import ip_address, ip_network
import httpx
from datetime import datetime, timezone
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, send_from_directory

load_dotenv()

PDS_HOST = os.getenv("PDS_HOST")
HANDLE = os.getenv("HANDLE")
PUBLICATION_URL = "https://atplan.io"
GLOBAL_UNICAST_V6 = ip_network("2000::/3")

app = Flask(__name__)

def format_timestamp(ts):
    try:
        ts = ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        dt = dt.astimezone(timezone.utc)
        return dt.strftime("%a %b %d %H:%M:%S UTC %Y")
    except Exception:
        return ts

def resolve_handle(handle):
    if handle.startswith("did:"):
        return handle
    response = httpx.get(
        f"{PDS_HOST}/xrpc/com.atproto.identity.resolveHandle",
        params={"handle": handle}
    )
    if response.status_code != 200:
        raise Exception(f"Could not resolve handle: {handle}")
    return response.json().get("did")

def get_pds_for_did(did):
    try:
        if did.startswith("did:plc:"):
            response = httpx.get(f"https://plc.directory/{did}")
            if response.status_code == 200:
                doc = response.json()
                for service in doc.get("service", []):
                    if service.get("id") == "#atproto_pds":
                        return service.get("serviceEndpoint") or ""
    except Exception:
        pass
    return None

class UnsafePDSEndpoint(ValueError):
    pass

def is_public_address(address):
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if address.version == 6:
        return (
            address in GLOBAL_UNICAST_V6
            and address.sixtofour is None
            and address.teredo is None
        )
    return True

def pds_get(did, method, params):
    endpoint = get_pds_for_did(did)
    path = f"/xrpc/{method}"
    if endpoint is None:
        return httpx.get(f"{PDS_HOST}{path}", params=params)

    if not isinstance(endpoint, str):
        raise UnsafePDSEndpoint("Invalid PDS endpoint")
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL as exc:
        raise UnsafePDSEndpoint("Invalid PDS endpoint") from exc
    if (url.scheme != "https" or not url.host or url.userinfo
            or url.path != "/" or url.query or url.fragment or "%" in url.host):
        raise UnsafePDSEndpoint("PDS endpoint must be a public HTTPS origin")

    try:
        answers = socket.getaddrinfo(
            url.raw_host.decode("ascii"), url.port or 443, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError) as exc:
        raise UnsafePDSEndpoint("Could not resolve PDS endpoint") from exc
    addresses = list(dict.fromkeys(ip_address(answer[4][0]) for answer in answers))
    if not addresses or any(not is_public_address(address) for address in addresses):
        raise UnsafePDSEndpoint("PDS endpoint must resolve to public addresses")

    # Connect to a checked IP while preserving the HTTP host and TLS identity.
    request = httpx.Request("GET", url.copy_with(path=path), params=params)
    request.extensions["sni_hostname"] = url.raw_host.decode("ascii")
    last_error = None
    with httpx.Client(trust_env=False, follow_redirects=False) as client:
        for address in addresses:
            pinned_request = client.build_request(
                "GET",
                request.url.copy_with(host=str(address)),
                headers={"Host": request.headers["Host"]},
                extensions=request.extensions,
            )
            try:
                return client.send(pinned_request)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_error = exc
    raise last_error

def fetch_plan(did):
    response = pds_get(
        did, "com.atproto.repo.getRecord",
        params={
            "repo": did,
            "collection": "io.atplan.plan",
            "rkey": "self"
        }
    )
    if response.status_code == 200:
        return response.json().get("value", {})
    return None

def fetch_record(did, collection, rkey):
    response = pds_get(
        did, "com.atproto.repo.getRecord",
        params={"repo": did, "collection": collection, "rkey": rkey}
    )
    if response.status_code == 200:
        return response.json().get("value", {})
    return None

def list_posts(did, cursor):
    params = {"repo": did, "collection": "site.standard.document", "limit": 50}
    seen = set()
    # Skip pages full of unrelated documents without allowing unbounded scans.
    for _ in range(5):
        if cursor:
            params["cursor"] = cursor
            seen.add(cursor)
        response = pds_get(did, "com.atproto.repo.listRecords", params=params)
        response.raise_for_status()
        page = response.json()
        records = page["records"]
        if not isinstance(records, list):
            raise ValueError("Invalid post history records")
        posts = []
        for record in records:
            rkey = record["uri"].rsplit("/", 1)[-1]
            value = record["value"]
            if rkey != "self" and value.get("site") == PUBLICATION_URL:
                posts.append({
                    "rkey": rkey,
                    "title": value.get("title") or "(untitled)",
                    "publishedAt": format_timestamp(value.get("publishedAt", ""))
                })
        cursor = page.get("cursor")
        if cursor and (not isinstance(cursor, str) or cursor in seen):
            raise ValueError("Invalid post history cursor")
        if posts or not cursor:
            posts.sort(key=lambda p: p["rkey"], reverse=True)
            break
    return posts, cursor

def has_plan_mirror(did, plan):
    text = plan.get("text") if plan else None
    if not did or not isinstance(text, str) or not text.strip():
        return False
    try:
        mirror = fetch_record(did, "site.standard.document", "self")
        return (
            isinstance(mirror, dict)
            and mirror.get("site") == PUBLICATION_URL
            and mirror.get("textContent") == text
        )
    except (httpx.HTTPError, ValueError, AttributeError):
        return False

def get_plan_for_handle(handle):
    try:
        did = resolve_handle(handle)
        plan = fetch_plan(did)
        if plan and plan.get("updatedAt"):
            plan["updatedAt"] = format_timestamp(plan["updatedAt"])
        if not plan:
            return None, handle, f"No .plan found for {handle}", did
        return plan, handle, None, did
    except Exception as e:
        return None, handle, str(e), None

@app.route("/")
@app.route("/", methods=["GET", "POST"])
def index():
    if request.method == "POST":
        handle = request.form.get("handle", "").strip().lstrip("@")
        if handle:
            return redirect(url_for("finger", handle=handle))
    owner_plan, owner_handle, owner_error, _ = get_plan_for_handle(HANDLE)
    return render_template("landing.html",
        owner_plan=owner_plan,
        owner_handle=owner_handle,
        owner_error=owner_error
    )

@app.route("/finger/<path:handle>")
def finger(handle):
    handle = handle.lstrip("@")
    plan, handle, error, did = get_plan_for_handle(handle)
    posts, next_cursor, history_error = [], None, False
    if did:
        try:
            posts, next_cursor = list_posts(did, request.args.get("cursor"))
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            history_error = True
    return render_template(
        "finger.html", plan=plan, handle=handle, error=error, did=did, posts=posts,
        next_cursor=next_cursor, history_error=history_error,
        has_mirror=has_plan_mirror(did, plan),
    )

@app.route("/finger/<path:handle>/post/<rkey>")
def finger_post(handle, rkey):
    handle = handle.lstrip("@")
    try:
        did = resolve_handle(handle)
    except Exception as e:
        return render_template("post.html", post=None, handle=handle, error=str(e), did=None, rkey=rkey)
    try:
        post = fetch_record(did, "site.standard.document", rkey)
    except UnsafePDSEndpoint as e:
        return render_template("post.html", post=None, handle=handle, error=str(e), did=None, rkey=rkey), 502
    if post and post.get("site") != PUBLICATION_URL:
        post = None
    if post and post.get("publishedAt"):
        post["publishedAt"] = format_timestamp(post["publishedAt"])
    error = None if post else f"No post found for {handle}/{rkey}"
    return render_template("post.html", post=post, handle=handle, error=error, did=did, rkey=rkey)

@app.route("/edit")
def edit():
    return render_template("edit.html")

@app.route("/client-metadata.json")
def client_metadata():
    return send_from_directory("static", "client-metadata.json",
                               mimetype="application/json")

@app.route("/lexicon/io.atplan.plan")
def lexicon():
    return send_from_directory("lexicon", "io.atplan.plan.json",
                               mimetype="application/json")

@app.route("/.well-known/site.standard.publication")
def standard_site_publication():
    did = resolve_handle(HANDLE)
    return f"at://{did}/site.standard.publication/self", 200, {"Content-Type": "text/plain"}

@app.route("/embed/<path:handle>")
def embed(handle):
    handle = handle.lstrip("@")
    plan, handle, error, did = get_plan_for_handle(handle)
    return render_template(
        "embed.html", plan=plan, handle=handle, error=error, did=did,
        has_mirror=has_plan_mirror(did, plan),
    )

if __name__ == "__main__":
    app.run(debug=True, port=5000)
