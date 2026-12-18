"""Remove a shop (tenant) and everything linked to it, found by its Instagram username.

    python -m scripts.remove_tenant --account ajahi_amit         # dry run: shows what would go, changes nothing
    python -m scripts.remove_tenant --account ajahi_amit --yes   # deletes it, in one transaction

Deletes the shop's messages, then the tenants row, which removes the rest through ON DELETE CASCADE: its users (and their
roles), social accounts, customers, conversations, messages, assignments, handovers, leads, knowledge, shop
media rows, campaigns, funnel submissions, notifications, audit log, payments and order integration.
Files in object storage (shop photos) are not deleted: their URLs are printed so you can remove them.
Refuses if the username matches more than one shop.
"""
import argparse
import asyncio

from sqlalchemy import delete, func, or_, select, text

from app.db.session import async_session_factory
from app.models.shop_media import ShopMedia
from app.models.social_account import SocialAccount
from app.models.tenant import Tenant

# Tables with a tenant_id column, counted for the dry run (messages are counted through conversations).
TENANT_TABLES = (
    "users", "social_accounts", "customers", "conversations", "sales_leads", "knowledge_documents", "shop_media",
    "campaigns", "campaign_links", "funnel_submissions", "notifications", "audit_logs", "payments", "order_integrations",
)


async def main(account: str, yes: bool) -> None:
    name = account.lstrip("@").strip()
    async with async_session_factory() as db:
        tenant_ids = (await db.execute(
            select(SocialAccount.tenant_id).where(or_(
                func.lower(SocialAccount.account_name) == name.lower(),
                func.lower(SocialAccount.meta["username"].astext) == name.lower(),
            )).distinct()
        )).scalars().all()
        if not tenant_ids:
            raise SystemExit(f"No shop has a connected account named @{name}. Nothing changed.")
        if len(tenant_ids) > 1:
            raise SystemExit(f"@{name} is linked to {len(tenant_ids)} shops ({', '.join(map(str, tenant_ids))}). "
                             "Nothing changed: remove the right one by hand.")
        tenant = await db.get(Tenant, tenant_ids[0])

        print(f"Shop: {tenant.name}  (tenant {tenant.id}, created {tenant.created_at:%Y-%m-%d})")
        for email, in (await db.execute(text("SELECT email FROM users WHERE tenant_id = :t"), {"t": tenant.id})):
            print(f"  user: {email}")
        for platform, acc in (await db.execute(text(
                "SELECT platform, account_name FROM social_accounts WHERE tenant_id = :t"), {"t": tenant.id})):
            print(f"  connected: {platform} {acc}")
        for table in TENANT_TABLES:
            n = await db.scalar(text(f"SELECT count(*) FROM {table} WHERE tenant_id = :t"), {"t": tenant.id})
            print(f"  {table:<20} {n}")
        n = await db.scalar(text("SELECT count(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id "
                                 "WHERE c.tenant_id = :t"), {"t": tenant.id})
        print(f"  {'messages':<20} {n}")
        urls = (await db.execute(select(ShopMedia.url).where(ShopMedia.tenant_id == tenant.id))).scalars().all()

        if not yes:
            print("\nDry run: nothing deleted. Run again with --yes to delete all of the above.")
            return
        # messages.sender_customer_id has no ON DELETE, so the cascade from customers would be refused while
        # their messages exist: delete the shop's messages first. Then one DELETE; Postgres cascades the rest.
        await db.execute(text("DELETE FROM messages m USING conversations c "
                              "WHERE c.id = m.conversation_id AND c.tenant_id = :t"), {"t": tenant.id})
        deleted = (await db.execute(delete(Tenant).where(Tenant.id == tenant.id))).rowcount
        if deleted != 1:
            raise SystemExit("Tenant was not deleted; nothing changed.")
        await db.commit()
        print(f"\nDeleted shop {tenant.name} and everything linked to it.")
        if urls:
            print("These shop photos are still in object storage; delete them there if you want them gone:")
            for u in urls:
                print(f"  {u}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--account", required=True, help="Instagram username, with or without @")
    p.add_argument("--yes", action="store_true", help="really delete (default is a dry run)")
    args = p.parse_args()
    asyncio.run(main(args.account, args.yes))
