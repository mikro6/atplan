import os
import re
import httpx
from datetime import datetime, timezone
from urllib.parse import urlsplit
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, send_from_directory

from identity import IdentityResolutionError, pds_get, resolve_handle as resolve_atproto_handle
from standard_site import DOCUMENT_COLLECTION, PUBLICATION_COLLECTION, PUBLICATION_URL, TID_PATTERN

load_dotenv()

PDS_HOST = os.getenv("PDS_HOST")
HANDLE = os.getenv("HANDLE")
PUBLICATION_RKEY = os.getenv("PUBLICATION_RKEY") or "self"
if PUBLICATION_RKEY != "self" and not TID_PATTERN.fullmatch(PUBLICATION_RKEY):
    raise ValueError("PUBLICATION_RKEY must be a valid timestamp ID")

MIRROR_PATH = re.compile(r"/finger/[^/]+")

app = Flask(__name__)

@app.template_filter()
def public_link(value):
    if not isinstance(value, str):
        return None
    url = value.strip(" ")
    if not url or any(
        char.isspace() or ord(char) < 32 or ord(char) == 127 or char == "\\"
        for char in url
    ):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme in ("http", "https") and parsed.hostname:
            return url
    except ValueError:
        pass
    return None

def format_timestamp(ts):
    try:
        ts = ts.replace("Z", "+00:00")
        dt = datetime.fromisoformat(ts)
        dt = dt.astimezone(timezone.utc)
        return dt.strftime("%a %b %d %H:%M:%S UTC %Y")
    except Exception:
        return ts

def resolve_handle(handle):
    return resolve_atproto_handle(handle, PDS_HOST)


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

def list_posts(did, cursor, mirror_rkey):
    params = {"repo": did, "collection": DOCUMENT_COLLECTION, "limit": 50}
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
            path = value.get("path")
            is_mirror = rkey in ("self", mirror_rkey) or (
                isinstance(path, str) and MIRROR_PATH.fullmatch(path)
            )
            if not is_mirror and value.get("site") == PUBLICATION_URL:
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

def plan_mirror_key(did, plan):
    text = plan.get("text") if plan else None
    if not did or not isinstance(text, str) or not text.strip():
        return None
    preferred = plan.get("mirrorRkey")
    keys = ("self",)
    if isinstance(preferred, str) and TID_PATTERN.fullmatch(preferred):
        keys = (preferred, "self")
    for rkey in keys:
        try:
            mirror = fetch_record(did, DOCUMENT_COLLECTION, rkey)
        except (httpx.HTTPError, ValueError, AttributeError):
            continue
        path = mirror.get("path") if isinstance(mirror, dict) else None
        if (
            isinstance(mirror, dict)
            and mirror.get("site") == PUBLICATION_URL
            and mirror.get("textContent") == text
            and (rkey == "self" or (isinstance(path, str) and MIRROR_PATH.fullmatch(path)))
        ):
            return rkey
    return None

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
            posts, next_cursor = list_posts(did, request.args.get("cursor"), (plan or {}).get("mirrorRkey"))
        except (httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError):
            history_error = True
    return render_template(
        "finger.html", plan=plan, handle=handle, error=error, did=did, posts=posts,
        next_cursor=next_cursor, history_error=history_error,
        mirror_rkey=plan_mirror_key(did, plan),
    )

@app.route("/finger/<path:handle>/post/<rkey>")
def finger_post(handle, rkey):
    handle = handle.lstrip("@")
    try:
        did = resolve_handle(handle)
    except Exception as e:
        return render_template("post.html", post=None, handle=handle, error=str(e), did=None, rkey=rkey)
    try:
        post = fetch_record(did, DOCUMENT_COLLECTION, rkey)
    except IdentityResolutionError as e:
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
    return f"at://{did}/{PUBLICATION_COLLECTION}/{PUBLICATION_RKEY}", 200, {"Content-Type": "text/plain"}

@app.route("/embed/<path:handle>")
def embed(handle):
    handle = handle.lstrip("@")
    plan, handle, error, did = get_plan_for_handle(handle)
    return render_template(
        "embed.html", plan=plan, handle=handle, error=error, did=did,
        mirror_rkey=plan_mirror_key(did, plan),
    )

if __name__ == "__main__":
    app.run(debug=True, port=5000)
