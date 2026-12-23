"""Application settings, loaded from environment / .env (see .env.example)."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    # Database
    database_url: str

    # JWT
    jwt_secret: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14

    # Encryption for Meta access tokens at rest (Fernet key)
    token_encryption_key: str

    # Instagram OAuth (Instagram API with Instagram Login)
    instagram_app_id: str = ""
    instagram_app_secret: str = ""
    meta_app_secret: str=""
    # Must match a redirect URI registered in the Meta app dashboard, e.g.
    # https://<tunnel>/api/v1/social-accounts/instagram/callback
    instagram_redirect_uri: str = ""
    instagram_scopes: str = "instagram_business_basic,instagram_business_manage_messages,instagram_business_content_publish"
    oauth_state_expire_minutes: int = 10
    # Overridable only so load tests can point the outbound DM/profile calls at a mock.
    instagram_graph_base: str = "https://graph.instagram.com"
    # Any string you also paste into the Meta dashboard's webhook "Verify token" field
    instagram_webhook_verify_token: str = ""
    # Same idea for Messenger (Meta app -> Webhooks -> Page). Pages webhooks are signed with META_APP_SECRET.
    facebook_webhook_verify_token: str = ""
    # Facebook Login (Connect Facebook button). The app secret is META_APP_SECRET. Redirect URI must be
    # registered under Facebook Login -> Settings, e.g. https://<host>/api/v1/social-accounts/facebook/callback
    facebook_app_id: str = ""
    facebook_redirect_uri: str = ""
    facebook_scopes: str = "pages_show_list,pages_messaging,pages_manage_metadata,pages_read_engagement"
    meta_app_secret: str=""

    # WhatsApp Cloud API — read only by scripts/connect_whatsapp.py, which stores the token
    # (encrypted) on the tenant's social_accounts row. System User token, doesn't expire.
    waba_token: str = ""
    waba_phone_number_id: str = ""
    # Connect WhatsApp button (Embedded Signup): App → Facebook Login for Business → Configurations →
    # the "WhatsApp Embedded Signup" one's id. Empty = only the link-by-id form.
    whatsapp_config_id: str = ""
    # Product bot (separate service, bot.utsavupahar.com): every WhatsApp payload holding a document is also posted
    # to WA_BOT_URL, signed with WA_BOT_SECRET (= the bot's WA_APP_SECRET); the bot ignores senders it doesn't
    # know. Sanchar still ingests everything as before. Either empty = off.
    wa_bot_url: str = ""
    wa_bot_secret: str = ""

    # New tenants may send this many AI replies per Nepal day (services/quota.py); 0 = no limit for new tenants.
    # Extra credit is given by the super admin (tenants.daily_ai_limit) after a manual payment check.
    trial_daily_ai_limit: int = 100
    support_phone: str = ""  # shown to a tenant who wants more credit
    support_email: str = ""

    # connectIPS Gateway (NCHL), for shops paying for a Sanchar plan (services/connectips.py). All from the
    # onboarding email; empty base URL = payments switched off. The .pfx is NCHL's signing key file (CREDITOR.pfx
    # in test): keep it out of git, mounted on the server.
    connectips_base_url: str = ""  # e.g. https://uat.connectips.com in test; NCHL gives the live one
    connectips_merchant_id: int = 0
    connectips_app_id: str = ""
    connectips_app_name: str = "Sanchar"
    connectips_password: str = ""
    connectips_pfx_path: str = ""
    connectips_pfx_password: str = ""

    # Where the callback sends the browser after a successful connect/login
    frontend_url: str = "http://localhost:3000"

    # Session cookie handed to the dashboard after OAuth
    session_cookie_name: str = "ns_session"
    cookie_secure: bool = False  # True in production (HTTPS); needed with SameSite=None
    cookie_samesite: str = "lax"  # "none" for cross-site frontend<->backend over HTTPS

    # LLM for auto-replies (Groq's OpenAI-compatible API)
    groq_api_key: str = ""
    llm_model: str = "openai/gpt-oss-120b"
    groq_url: str = "https://api.groq.com/openai/v1/chat/completions"  # overridable for load tests
    # Suggests a name + tags for uploaded shop photos (same Groq key). Any Groq model that takes images.
    vision_model: str = "qwen/qwen3.8-27b"
    # Shops whose bot may answer a customer's product photo (services/photo_match.py): tenant ids, comma-separated, or
    # "all". Empty = every customer photo goes to a person.
    photo_match_tenants: str = ""
    # "In stock" counts as available in a photo answer only if a person set it within this long; older = the team checks.
    stock_confirm_hours: int = 24
    # Hosts a business's own online-order system may live on (services/kitchen.py): the server calls that
    # URL, so it is never a free-text field. Comma-separated.
    kitchen_hosts: str = "admin.thecubeventure.com"
    # After a person replies in a chat, the bot stays quiet this long (refreshed by every reply of theirs).
    human_pause_minutes: int = 10

    # Test each pooled connection with a round trip before use. The reply worker turns it off (DB_POOL_PRE_PING=false):
    # it costs ~2ms of CPU per reply, and a dead connection there just fails one job, which the queue retries.
    db_pool_pre_ping: bool = True
    # Connections each process keeps open, and how many more it may open at a peak. Every uvicorn process and every
    # reply worker has its own pool: keep the sum of (size + overflow) under Postgres max_connections (100), with room
    # for migrations and a psql session. The defaults suit one process; docker-compose and manifest/ set smaller ones.
    db_pool_size: int = 15
    db_max_overflow: int = 5

    # RabbitMQ for the reply queue (e.g. amqp://guest:guest@localhost:5672/). Empty = replies run in-process.
    rabbitmq_url: str = ""
    reply_max_age_minutes: int = 10  # a queued reply older than this is dropped, not sent late
    reply_concurrency: int = 20  # model calls in flight per process, and jobs a reply worker takes at once
    reply_retry_seconds: int = 30  # wait before a failed job is tried again (3 tries, then replies.dead)
    # Wait this long after a customer's message before answering it. Messages they send meanwhile get one reply,
    # to the last, with the others in its history. Changing it on a running broker: delete replies.wait first.
    reply_delay_seconds: int = 3

    # How long a process reuses a tenant's shop-knowledge text before re-reading it (0 = never). An edit or a
    # sold-out toggle reaches the bot within this long.
    knowledge_cache_seconds: int = 30

    # How long a webhook handler may reuse a looked-up social account before re-reading it (seconds, 0 = never).
    account_cache_seconds: int = 30

    # Object storage (MinIO / any S3) for admin-uploaded shop images. Empty keys = uploads disabled.
    s3_endpoint: str = ""
    s3_bucket: str = "sanchar"
    s3_access_key: str = ""
    s3_secret_key: str = ""
    s3_region: str = "us-east-1"
    s3_public_base_url: str = ""  # e.g. https://minio.utsavupahar.com/sanchar

    # Outgoing mail (SMTP). Port 465 -> implicit TLS, anything else -> STARTTLS.
    # Empty mail_host = dev mode: the link is logged instead of sent.
    mail_host: str = ""
    mail_port: int = 587
    mail_username: str = ""
    mail_password: str = ""
    mail_from_address: str = ""
    mail_from_name: str = "Sanchar"
    email_verify_expire_hours: int = 24
    superadmin_email: str = ""  # told about website orders (funnel tool notify_superadmin)
    signup_notify_email: str = ""  # told about each new workspace (email or Instagram sign-up); empty = nobody

    # App
    environment: str = "development"

    @property
    def facebook_configured(self) -> bool:
        return bool(self.facebook_app_id and self.meta_app_secret and self.facebook_redirect_uri)

    @property
    def instagram_configured(self) -> bool:
        return bool(
            self.instagram_app_id
            and self.instagram_app_secret
            and self.instagram_redirect_uri
        )


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton."""
    return Settings()  # type: ignore[call-arg]


settings = get_settings()
