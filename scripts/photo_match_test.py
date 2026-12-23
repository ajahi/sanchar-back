"""What the bot would answer to customer photos, without sending or storing anything. Real model calls (4 per photo at most).

    python -m scripts.photo_match_test <tenant_id> photos/*.jpg

Try 100+ real customer photos before adding a shop to PHOTO_MATCH_TENANTS: include items the shop does not sell and
near-identical ones. Every "match" on the wrong item is what must not happen; "options" and "none" are safe.
"""
import asyncio
import base64
import mimetypes
import sys
from pathlib import Path

from app.db.session import async_session_factory
from app.services import photo_match


async def main(tenant_id: str, files: list[str]) -> None:
    async with async_session_factory() as db:
        items = await photo_match.catalog(db, tenant_id)
    print(f"{len(items)} named photos in the shop")
    for f in files:
        kind = mimetypes.guess_type(f)[0] or "image/jpeg"
        m = await photo_match.find(f"data:{kind};base64,{base64.b64encode(Path(f).read_bytes()).decode()}", items)
        print(f"\n{f}: {m.outcome.upper()} {[f'{i.title} ({photo_match.stock_state(i)})' for i in m.items]} {m.why}")
        if m.items:
            print("  ", photo_match.reply_text(m))


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1], sys.argv[2:]))
