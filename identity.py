import re
import socket
from ipaddress import ip_address, ip_network

import httpx

GLOBAL_UNICAST_V6 = ip_network("2000::/3")
PLC_DID = re.compile(r"did:plc:[a-z2-7]{24}")
WEB_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?",
    re.IGNORECASE | re.ASCII,
)
RESERVED_TLDS = {"alt", "arpa", "example", "internal", "invalid", "local", "localhost", "onion", "test"}


class IdentityResolutionError(ValueError):
    pass


def resolve_handle(handle, resolver):
    if not handle:
        raise IdentityResolutionError("Enter a handle or DID")
    if handle.startswith("did:"):
        return handle
    response = httpx.get(
        f"{resolver}/xrpc/com.atproto.identity.resolveHandle",
        params={"handle": handle},
    )
    if response.status_code != 200:
        raise IdentityResolutionError(f"Could not resolve handle: {handle}")
    try:
        document = response.json()
    except ValueError as exc:
        raise IdentityResolutionError(f"Invalid handle resolution response for {handle}") from exc
    did = document.get("did") if isinstance(document, dict) else None
    if not isinstance(did, str) or not did.startswith("did:"):
        raise IdentityResolutionError(f"No DID returned for {handle}")
    return did


def get_pds_for_did(did):
    if PLC_DID.fullmatch(did):
        endpoint, path = "https://plc.directory", f"/{did}"
    elif did.startswith("did:web:"):
        host = did.removeprefix("did:web:")
        if (
            len(host) > 253 or not WEB_HOST.fullmatch(host)
            or host.rsplit(".", 1)[-1].lower() in RESERVED_TLDS
        ):
            raise IdentityResolutionError("Invalid hostname for an AT Protocol did:web")
        endpoint, path = f"https://{host}", "/.well-known/did.json"
    else:
        raise IdentityResolutionError("Unsupported or invalid AT Protocol DID")

    try:
        response = public_https_get(endpoint, path)
        response.raise_for_status()
        document = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise IdentityResolutionError(f"Could not resolve DID document for {did}") from exc
    if not isinstance(document, dict) or document.get("id") != did:
        raise IdentityResolutionError(f"DID document ID does not match {did}")
    services = document.get("service")
    if isinstance(services, list):
        for service in services:
            if (
                isinstance(service, dict)
                and service.get("id") in ("#atproto_pds", f"{did}#atproto_pds")
                and service.get("type") == "AtprotoPersonalDataServer"
            ):
                return service.get("serviceEndpoint")
    raise IdentityResolutionError(f"No PDS service found for {did}")


def pds_get(did, method, params):
    return public_https_get(get_pds_for_did(did), f"/xrpc/{method}", params)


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


def public_https_get(endpoint, path, params=None):
    if not isinstance(endpoint, str):
        raise IdentityResolutionError("Invalid HTTPS endpoint")
    try:
        url = httpx.URL(endpoint)
    except httpx.InvalidURL as exc:
        raise IdentityResolutionError("Invalid HTTPS endpoint") from exc
    if (url.scheme != "https" or not url.host or url.userinfo
            or url.path != "/" or url.query or url.fragment or "%" in url.host):
        raise IdentityResolutionError("Endpoint must be a public HTTPS origin")

    try:
        answers = socket.getaddrinfo(
            url.raw_host.decode("ascii"), url.port or 443, type=socket.SOCK_STREAM
        )
    except (OSError, UnicodeError) as exc:
        raise IdentityResolutionError("Could not resolve HTTPS endpoint") from exc
    addresses = list(dict.fromkeys(ip_address(answer[4][0]) for answer in answers))
    if not addresses or any(not is_public_address(address) for address in addresses):
        raise IdentityResolutionError("Endpoint must resolve to public addresses")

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
