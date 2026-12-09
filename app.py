import os
import httpx
from datetime import datetime, timezone
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, send_from_directory

from identity import IdentityResolutionError, pds_get, resolve_handle as resolve_atproto_handle

load_dotenv()

PDS_HOST = os.getenv("PDS_HOST")
HANDLE = os.getenv("HANDLE")
PUBLICATION_URL = "https://atplan.io"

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
