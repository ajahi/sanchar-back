from app.api.v1.shop_media import _sniff


def test_sniff_accepts_real_images_only() -> None:
    assert _sniff(b"\xff\xd8\xff\xe0rest") == ("jpg", "image/jpeg")
    assert _sniff(b"\x89PNG\r\n\x1a\nrest") == ("png", "image/png")
    assert _sniff(b"RIFF\x00\x00\x00\x00WEBPrest") == ("webp", "image/webp")
    assert _sniff(b"GIF89a") is None  # not allowed
    assert _sniff(b"<svg onload=alert(1)>") is None  # an extension or content-type claim can't smuggle this in


def test_post_to_instagram(monkeypatch) -> None:
    """Post an uploaded photo: post id + link kept; the next Instagram sync matches it without
    replacing our permanent url. Runs in a rolled-back transaction."""
    import asyncio

    import pytest
    from fastapi import HTTPException

    from app.api.v1 import shop_media as api
    from app.core.security import encrypt_token
    from app.db.session import async_session_factory
    from app.models.shop_media import ShopMedia
    from app.models.social_account import SocialAccount
    from app.models.tenant import Tenant
    from app.schemas.shop_media import PostIn

    posted: list[tuple] = []

    async def fake_publish(token, account_id, url, caption):
        posted.append((account_id, url, caption))
        return {"id": "17890001", "permalink": "https://www.instagram.com/p/abc/"}

    async def fake_fetch(token, limit):  # Instagram now lists that same post, with an expiring CDN url
        return [{"id": "17890001", "media_type": "IMAGE", "media_url": "https://cdn.ig/expiring.jpg",
                 "caption": "New sharara!", "permalink": "https://www.instagram.com/p/abc/"}]

    monkeypatch.setattr(api.instagram, "publish_image", fake_publish)
    monkeypatch.setattr(api.instagram, "fetch_media", fake_fetch)

    async def run() -> None:
        async with async_session_factory() as db:
            db.commit = db.flush  # stay inside the rolled-back transaction
            t = Tenant(name="Post T")
            db.add(t)
            await db.flush()
            photo = ShopMedia(tenant_id=t.id, source="upload", url="https://storage/ours.jpg")
            imported = ShopMedia(tenant_id=t.id, source="instagram", ig_media_id="old", url="https://cdn.ig/old.jpg")
            db.add_all([photo, imported])
            await db.flush()

            with pytest.raises(HTTPException) as e:  # no Instagram account connected
                await api.post_to_instagram(photo.id, PostIn(caption="x"), t, db)
            assert e.value.status_code == 409

            db.add(SocialAccount(tenant_id=t.id, platform="instagram", external_account_id="ig-1",
                                 access_token_encrypted=encrypt_token("tok")))
            await db.flush()
            with pytest.raises(HTTPException) as e:  # only our uploads can be posted
                await api.post_to_instagram(imported.id, PostIn(), t, db)
            assert e.value.status_code == 422

            out = await api.post_to_instagram(photo.id, PostIn(caption="  New sharara!  "), t, db)
            assert posted == [("ig-1", "https://storage/ours.jpg", "New sharara!")]
            assert (out.ig_media_id, out.permalink, out.caption) == ("17890001", "https://www.instagram.com/p/abc/", "New sharara!")
            with pytest.raises(HTTPException) as e:  # not twice
                await api.post_to_instagram(photo.id, PostIn(), t, db)
            assert e.value.status_code == 409

            api._last_sync.pop(t.id, None)
            await api._sync_instagram(db, t.id)
            await db.refresh(photo)
            assert photo.url == "https://storage/ours.jpg" and photo.source == "upload"  # matched, url kept
            rows = (await db.execute(api.select(ShopMedia).where(ShopMedia.tenant_id == t.id))).scalars().all()
            assert len(rows) == 2  # no duplicate row for the post
            await db.rollback()

    asyncio.run(run())


def test_post_through_a_facebook_page(monkeypatch) -> None:
    """No Instagram login: the photo goes to the Page's linked Instagram with the Page token on graph.facebook.com;
    two linked accounts need a choice."""
    import asyncio

    import pytest
    from fastapi import HTTPException

    from app.api.v1 import shop_media as api
    from app.core.security import encrypt_token
    from app.db.session import async_session_factory
    from app.models.shop_media import ShopMedia
    from app.models.social_account import SocialAccount
    from app.models.tenant import Tenant
    from app.schemas.shop_media import PostIn

    posted: list[tuple] = []

    async def fake_publish(token, account_id, url, caption, graph_base="direct"):
        posted.append((token, account_id, graph_base))
        return {"id": f"post-{len(posted)}", "permalink": None}

    async def fake_username(token, ig_id):
        return f"name_of_{ig_id}"

    monkeypatch.setattr(api.instagram, "publish_image", fake_publish)
    monkeypatch.setattr(api.publishing.facebook, "fetch_instagram_username", fake_username)

    def page(t, n, ig):
        return SocialAccount(tenant_id=t.id, platform="facebook", external_account_id=f"page-{n}", account_name=f"Page {n}",
                             access_token_encrypted=encrypt_token(f"page-token-{n}"), meta={"linked_instagram_id": ig})

    async def run() -> None:
        async with async_session_factory() as db:
            db.commit = db.flush
            t = Tenant(name="Page T")
            db.add(t)
            await db.flush()
            photos = [ShopMedia(tenant_id=t.id, source="upload", url=f"https://storage/{i}.jpg") for i in range(2)]
            db.add_all([*photos, page(t, 0, None)])  # a Page with no Instagram linked is not a destination
            await db.flush()
            with pytest.raises(HTTPException) as e:
                await api.post_to_instagram(photos[0].id, PostIn(), t, db)
            assert e.value.status_code == 409

            first = page(t, 1, "ig-a")
            db.add(first)
            await db.flush()
            await api.post_to_instagram(photos[0].id, PostIn(), t, db)
            assert posted == [("page-token-1", "ig-a", api.publishing.facebook.GRAPH_BASE)]

            second = page(t, 2, "ig-b")
            db.add(second)
            await db.flush()
            with pytest.raises(HTTPException) as e:
                await api.post_to_instagram(photos[1].id, PostIn(), t, db)
            assert e.value.status_code == 409 and len(posted) == 1
            assert [(x.username, x.page_name) for x in await api.instagram_targets(t, db)] == [("name_of_ig-a", "Page 1"), ("name_of_ig-b", "Page 2")]
            await api.post_to_instagram(photos[1].id, PostIn(account_id=second.id), t, db)
            assert posted[-1][:2] == ("page-token-2", "ig-b")
            await db.rollback()

    asyncio.run(run())


def test_post_to_facebook_page(monkeypatch) -> None:
    """The photo goes on the Page once, with its token; two Pages need a choice."""
    import asyncio

    import pytest
    from fastapi import HTTPException

    from app.api.v1 import shop_media as api
    from app.core.security import encrypt_token
    from app.db.session import async_session_factory
    from app.models.shop_media import ShopMedia
    from app.models.social_account import SocialAccount
    from app.models.tenant import Tenant
    from app.schemas.shop_media import PostIn

    posted: list[tuple] = []

    async def fake_publish(token, page_id, url, caption):
        posted.append((token, page_id, caption))
        return {"id": "p_1", "permalink": "https://www.facebook.com/p_1"}

    monkeypatch.setattr(api.facebook, "publish_photo", fake_publish)

    def page(t, n):
        return SocialAccount(tenant_id=t.id, platform="facebook", external_account_id=f"fbpage-{n}", account_name=f"Page {n}",
                             access_token_encrypted=encrypt_token(f"page-token-{n}"))

    async def run() -> None:
        async with async_session_factory() as db:
            db.commit = db.flush
            t = Tenant(name="FB T")
            db.add(t)
            await db.flush()
            photo = ShopMedia(tenant_id=t.id, source="upload", url="https://storage/fb.jpg")
            db.add(photo)
            await db.flush()
            with pytest.raises(HTTPException) as e:
                await api.post_to_facebook(photo.id, PostIn(), t, db)
            assert e.value.status_code == 409

            first, second = page(t, 1), page(t, 2)
            db.add_all([first, second])
            await db.flush()
            with pytest.raises(HTTPException) as e:
                await api.post_to_facebook(photo.id, PostIn(), t, db)
            assert e.value.status_code == 409 and not posted
            out = await api.post_to_facebook(photo.id, PostIn(caption=" Hi ", account_id=second.id), t, db)
            assert posted == [("page-token-2", "fbpage-2", "Hi")] and out.fb_post_id == "p_1" and out.ig_media_id is None
            with pytest.raises(HTTPException) as e:  # not twice
                await api.post_to_facebook(photo.id, PostIn(account_id=second.id), t, db)
            assert e.value.status_code == 409
            await db.rollback()

    asyncio.run(run())


def test_clean_tags_and_vision_parse() -> None:
    from app.schemas.shop_media import MAX_TAGS, ShopMediaPatch, clean_tags
    from app.services.vision import parse

    assert clean_tags(["Red", " #Matte ", "red", "", "Gold  Plated"]) == ["red", "matte", "gold plated"]
    assert len(clean_tags([f"t{i}" for i in range(20)])) == MAX_TAGS
    assert ShopMediaPatch(tags=["Lipstick", "LIPSTICK"]).tags == ["lipstick"]
    assert ShopMediaPatch(title="x").tags is None  # not sent = left alone

    # a reasoning model's thinking and chatter around the JSON are ignored
    answer = '<think>looks like {lipstick}</think>Sure! {"title": "  Red Matte  Lipstick ", "tags": ["Lipstick", "red", 5]}'
    assert parse(answer) == {"title": "Red Matte Lipstick", "tags": ["lipstick", "red", "5"]}
    assert parse('{"title": 3, "tags": "red"}') == {"title": None, "tags": []}  # wrong types dropped, not trusted
    for bad in ("no json here", "[1, 2]", "{broken"):
        try:
            parse(bad)
        except ValueError:
            continue
        raise AssertionError(f"parse accepted {bad!r}")


def test_suggest_then_confirm_tags(monkeypatch) -> None:
    """Suggest sends the shop's existing tags to the model and saves nothing; PATCH saves the admin's pick.
    Runs in a rolled-back transaction."""
    import asyncio

    import pytest
    from fastapi import HTTPException

    from app.api.v1 import shop_media as api
    from app.db.session import async_session_factory
    from app.models.shop_media import ShopMedia
    from app.models.tenant import Tenant
    from app.schemas.shop_media import ShopMediaPatch

    seen: list[tuple] = []

    async def fake_suggest(url, vocabulary):
        seen.append((url, sorted(vocabulary)))
        return {"title": "Red Matte Lipstick", "tags": ["lipstick", "red"]}

    monkeypatch.setattr(api.vision, "suggest", fake_suggest)
    monkeypatch.setattr(api.settings, "groq_api_key", "test-key")

    async def run() -> None:
        async with async_session_factory() as db:
            db.commit = db.flush  # stay inside the rolled-back transaction
            t, other = Tenant(name="Tag T"), Tenant(name="Other T")
            db.add_all([t, other])
            await db.flush()
            tagged = ShopMedia(tenant_id=t.id, source="upload", url="https://s/1.jpg", tags=["kajal", "black"])
            new = ShopMedia(tenant_id=t.id, source="upload", url="https://s/2.jpg")
            theirs = ShopMedia(tenant_id=other.id, source="upload", url="https://s/3.jpg", tags=["secret"])
            db.add_all([tagged, new, theirs])
            await db.flush()

            got = await api.suggest_tags(new.id, t, db)
            assert got["tags"] == ["lipstick", "red"]
            assert seen == [("https://s/2.jpg", ["black", "kajal"])]  # only this shop's tags, never another's
            await db.refresh(new)
            assert new.tags == [] and new.title is None  # a suggestion is not saved

            with pytest.raises(HTTPException) as e:  # another shop's photo
                await api.suggest_tags(theirs.id, t, db)
            assert e.value.status_code == 404

            saved = await api.update_media(new.id, ShopMediaPatch(title="Red Lipstick", tags=["Lipstick", "Matte"]), t, db)
            assert (saved.title, saved.tags) == ("Red Lipstick", ["lipstick", "matte"])
            await db.rollback()

    asyncio.run(run())
