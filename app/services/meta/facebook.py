"""Facebook Messenger (Pages) — send and read through a Page access token.

No OAuth hop here: the Channels page links a Page by its id + Page access token
(POST /social-accounts/facebook), stored encrypted on social_accounts
(platform="facebook", external_account_id=page_id). Inbound messages arrive on the shared Meta
webhook (webhooks.py, object "page"); same event shape as Instagram, signed with META_APP_SECRET.
Function names and return shapes match instagram.py so the inbox and reply pipeline treat both alike.
"""
import logging
from urllib.parse import urlencode

import httpx

from app.core.config import settings

from app.services import http_client
from app.services.http_client import SSL_CTX
from app.services.meta.instagram import API_VERSION

GRAPH_BASE = "https://graph.facebook.com"
# messages = customer DMs; message_echoes = replies sent from the Page inbox (pauses the bot).
SUBSCRIBED_FIELDS = "messages,message_echoes"

log = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(15.0)


DIALOG_URL = f"https://www.facebook.com/{API_VERSION}/dialog/oauth"


def build_authorize_url(state: str) -> str:
    """Facebook Login: the URL to send the browser to. The admin ticks which Pages to grant."""
    params = {
        "client_id": settings.facebook_app_id,
        "redirect_uri": settings.facebook_redirect_uri,
        "state": state,
        "scope": settings.facebook_scopes,
        "response_type": "code",
    }
    return f"{DIALOG_URL}?{urlencode(params)}"


async def _token_call(params: dict) -> str:
    params = {"client_id": settings.facebook_app_id, "client_secret": settings.meta_app_secret, **params}
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.get(f"{GRAPH_BASE}/{API_VERSION}/oauth/access_token", params=params)
        resp.raise_for_status()
        return resp.json()["access_token"]


async def exchange_popup_code(code: str) -> str:
    """A code from the JS SDK popup (no redirect_uri) -> its token. For Embedded Signup that is the
    business's own system-user token, which doesn't expire."""
    return await _token_call({"code": code})


async def exchange_code_for_long_lived_token(code: str) -> str:
    """code -> short-lived user token -> ~60-day user token. Page tokens derived from a long-lived
    user token do not expire."""
    short = await _token_call({"redirect_uri": settings.facebook_redirect_uri, "code": code})
    return await _token_call({"grant_type": "fb_exchange_token", "fb_exchange_token": short})


async def fetch_user_pages(user_token: str) -> list[dict]:
    """[{id, name, access_token}] for the Pages the admin granted. ponytail: first 100, no paging.

    /me/accounts leaves out a Page the person reaches through a Business portfolio (listing those needs
    business_management, which we don't ask for), even when they ticked it in the popup. Such a Page is
    still in the token's granular scopes (Meta's record of the grant) and gives its token when asked by id."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/{API_VERSION}/me/accounts",
            params={"fields": "id,name,access_token", "limit": 100},
            headers=_auth(user_token),
        )
        resp.raise_for_status()
        pages = resp.json().get("data", [])
        grant = await client.get(
            f"{GRAPH_BASE}/{API_VERSION}/debug_token",
            params={"input_token": user_token, "access_token": f"{settings.facebook_app_id}|{settings.meta_app_secret}"},
        )
        scopes = grant.json().get("data", {}).get("granular_scopes", []) if grant.is_success else []
        granted = next((s.get("target_ids", []) for s in scopes if s.get("scope") == "pages_show_list"), [])
        for page_id in set(granted) - {p.get("id") for p in pages}:
            page = await client.get(
                f"{GRAPH_BASE}/{API_VERSION}/{page_id}", params={"fields": "id,name,access_token"}, headers=_auth(user_token)
            )
            if page.is_success:
                pages.append(page.json())
            else:
                log.warning("facebook page %s was granted but not readable: %s", page_id, page.text[:300])
        return pages


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}  # header, so the token isn't in logged URLs


async def fetch_page(access_token: str) -> dict:
    """{id, name} of the Page the token belongs to — also proves the token works.
    A user token answers with the user's own id, which link_facebook rejects."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/{API_VERSION}/me", params={"fields": "id,name"}, headers=_auth(access_token)
        )
        resp.raise_for_status()
        return resp.json()


async def subscribe_page(access_token: str, page_id: str) -> None:
    """Have Meta deliver this Page's Messenger webhooks to our app. Without it the Page sends fine
    but its customers' messages never reach us. Repeating it is harmless."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.post(
            f"{GRAPH_BASE}/{API_VERSION}/{page_id}/subscribed_apps",
            params={"subscribed_fields": SUBSCRIBED_FIELDS},
            headers=_auth(access_token),
        )
        resp.raise_for_status()


async def unsubscribe_page(access_token: str, page_id: str) -> None:
    """Stop Meta delivering this Page's webhooks to our app (undoes subscribe_page)."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.delete(
            f"{GRAPH_BASE}/{API_VERSION}/{page_id}/subscribed_apps", headers=_auth(access_token)
        )
        resp.raise_for_status()


async def fetch_subscribed_fields(access_token: str, page_id: str) -> list[str]:
    """Webhook fields Meta delivers for this Page to our app. Empty = no webhooks."""
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/{API_VERSION}/{page_id}/subscribed_apps", headers=_auth(access_token)
        )
        resp.raise_for_status()
        return [f for app in resp.json().get("data", []) for f in app.get("subscribed_fields", [])]


async def fetch_linked_instagram(access_token: str, page_id: str) -> str | None:
    """Id of the Instagram professional account Meta has linked to this Page (the same id Instagram
    Login gives us), or None if there is none or Meta didn't answer. The only ownership proof a Page
    token can give; "same Business portfolio" needs business_management, which we don't have."""
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
            resp = await client.get(
                f"{GRAPH_BASE}/{API_VERSION}/{page_id}",
                params={"fields": "instagram_business_account{id,username}"},
                headers=_auth(access_token),
            )
            resp.raise_for_status()
            return (resp.json().get("instagram_business_account") or {}).get("id")
    except httpx.HTTPError as exc:
        log.warning("facebook linked-instagram lookup failed for page=%s: %r", page_id, exc)
        return None


async def fetch_instagram_username(access_token: str, ig_id: str) -> str | None:
    """@name of the Instagram account linked to a Page (needs instagram_basic), or None."""
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
            resp = await client.get(f"{GRAPH_BASE}/{API_VERSION}/{ig_id}", params={"fields": "username"}, headers=_auth(access_token))
            resp.raise_for_status()
            return resp.json().get("username")
    except httpx.HTTPError as exc:
        log.warning("linked instagram username lookup failed for %s: %r", ig_id, exc)
        return None


# ---- Publishing (pages_manage_posts) ----
async def publish_photo(access_token: str, page_id: str, image_url: str, caption: str) -> dict:
    """Post one photo on the Page; Facebook downloads it from the public url.
    Returns {"id": post id, "permalink": post url or None}."""
    base = f"{GRAPH_BASE}/{API_VERSION}"
    async with httpx.AsyncClient(timeout=httpx.Timeout(60.0), verify=SSL_CTX) as client:
        resp = await client.post(f"{base}/{page_id}/photos", params={"url": image_url, "caption": caption}, headers=_auth(access_token))
        resp.raise_for_status()
        post_id = resp.json().get("post_id") or resp.json()["id"]
        try:  # the post is already live: a failed link lookup must not report it as failed (a retry would post twice)
            resp = await client.get(f"{base}/{post_id}", params={"fields": "permalink_url"}, headers=_auth(access_token))
            link = resp.json().get("permalink_url") if resp.is_success else None
        except (httpx.HTTPError, ValueError):
            link = None
        return {"id": post_id, "permalink": link}


async def _send(access_token: str, page_id: str, recipient_psid: str, message: dict, human_agent: bool = False) -> dict:
    # RESPONSE = a reply inside the 24h window after the customer's last message; outside it Meta
    # answers 400 (code 10 / subcode 2018278), which the inbox surfaces as a 502 with Meta's text.
    # human_agent: a person's reply between 24h and 7 days (Human Agent feature). Never for AI or automated sends.
    kind = {"messaging_type": "MESSAGE_TAG", "tag": "HUMAN_AGENT"} if human_agent else {"messaging_type": "RESPONSE"}
    body = {"recipient": {"id": recipient_psid}, **kind, "message": message}
    return await http_client.request_json(
        "POST", f"{GRAPH_BASE}/{API_VERSION}/{page_id}/messages", json=body, headers=_auth(access_token)
    )


async def send_text(access_token: str, page_id: str, recipient_psid: str, text: str, human_agent: bool = False) -> dict:
    """Send a text message from the Page. Returns {recipient_id, message_id}."""
    return await _send(access_token, page_id, recipient_psid, {"text": text}, human_agent)


async def send_image(access_token: str, page_id: str, recipient_psid: str, image_url: str) -> dict:
    """Send an image by public URL (Meta fetches it). Returns {recipient_id, message_id}."""
    return await _send(
        access_token, page_id, recipient_psid, {"attachment": {"type": "image", "payload": {"url": image_url}}}
    )


async def fetch_conversations_page(
    access_token: str, limit: int = 5, after: str | None = None
) -> tuple[list[dict], str | None]:
    """`limit` Messenger threads (newest first, or older than the `after` cursor) with their recent
    messages, plus the cursor for the next page, None when there are no more. A Page token makes /me the Page."""
    params = {
        "platform": "messenger",
        "fields": "id,updated_time,participants,messages{id,created_time,from,message,attachments}",
        "limit": limit,
    }
    if after:
        params["after"] = after
    async with httpx.AsyncClient(timeout=_TIMEOUT, verify=SSL_CTX) as client:
        resp = await client.get(
            f"{GRAPH_BASE}/{API_VERSION}/me/conversations", params=params, headers=_auth(access_token)
        )
        resp.raise_for_status()
        body = resp.json()
        paging = body.get("paging") or {}
        return body.get("data", []), (paging.get("cursors") or {}).get("after") if paging.get("next") else None


async def fetch_recent_conversations(access_token: str, limit: int = 5) -> list[dict]:
    """Newest `limit` Messenger threads with their recent messages."""
    return (await fetch_conversations_page(access_token, limit))[0]


async def fetch_customer_profile(access_token: str, psid: str) -> dict:
    """Best-effort {name} of a Messenger user (no username on Messenger); {} on any failure."""
    try:
        return await http_client.request_json(
            "GET", f"{GRAPH_BASE}/{API_VERSION}/{psid}", params={"fields": "name"}, headers=_auth(access_token)
        )
    except httpx.HTTPError as exc:
        body = exc.response.text if isinstance(exc, httpx.HTTPStatusError) else str(exc)
        log.warning("facebook profile fetch failed for psid=%s: %s", psid, body)
        return {}
