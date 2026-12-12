"""Static domain knowledge used by the heuristic agents.

This describes *what to check*, never current prices, policies or capabilities. Anything time-sensitive
(pricing, platform rules) is phrased as "verify before relying on it".
"""

from __future__ import annotations

# key -> definition. `kw` are matched against the lower-cased idea text.
INTEGRATIONS: dict[str, dict] = {
    "whatsapp": {
        "kw": ["whatsapp"],
        "name": "WhatsApp Business Platform (official Cloud API)",
        "purpose": "Receive customer messages through webhooks and reply through the approved API",
        "creds": [
            ("WHATSAPP_ACCESS_TOKEN", "System-user token from your Meta developer app"),
            ("WHATSAPP_PHONE_NUMBER_ID", "From the WhatsApp product in the Meta app"),
            ("WHATSAPP_APP_SECRET", "Used to verify webhook signatures"),
            ("WHATSAPP_VERIFY_TOKEN", "A string you choose for the webhook handshake"),
        ],
        "security": [
            "Verify the webhook signature on every inbound request; reject unsigned ones.",
            "Message only people who opted in; follow Meta's current messaging-window and template rules.",
            "Deduplicate webhook deliveries; Meta can deliver the same event more than once.",
        ],
        "cost": ("WhatsApp message fees", "usage_based", "Meta bills by message category. Check the current rate card before quoting a client; not estimated here."),
    },
    "voice": {
        "kw": ["voice agent", "voice call", "calling agent", "ai call", "phone call", "call the lead", "telephony", "outbound call"],
        "name": "Telephony and voice provider",
        "purpose": "Place or receive calls and run a voice conversation",
        "creds": [
            ("TELEPHONY_ACCOUNT_ID", "From the approved telephony provider"),
            ("TELEPHONY_AUTH_TOKEN", "From the approved telephony provider"),
            ("VOICE_PROVIDER_API_KEY", "From the speech/voice provider"),
        ],
        "security": [
            "Record consent and honour opt-out before any outbound call.",
            "Check local calling-hour and do-not-disturb rules before any live call; this is a legal precondition, not an option.",
            "Tell callers they are speaking to an automated agent.",
        ],
        "cost": ("Call minutes and speech processing", "usage_based", "Billed per minute by the providers. Check current pricing; not estimated here."),
    },
    "instagram": {
        "kw": ["instagram", "reel"],
        "name": "Instagram Graph API",
        "purpose": "Publish approved content and read insights",
        "creds": [
            ("META_APP_ID", "Meta developer app"),
            ("META_APP_SECRET", "Meta developer app"),
            ("IG_ACCESS_TOKEN", "Token for a Business or Creator account"),
            ("IG_BUSINESS_ACCOUNT_ID", "Linked Instagram Business/Creator account"),
        ],
        "security": ["Use only official, authorised publishing; no password sharing, no scraping, no fake engagement."],
        "cost": ("Instagram API access", "free", "No fee is known, but eligibility, account type and rate limits must be checked against Meta's current rules."),
    },
    "n8n": {
        "kw": ["n8n"],
        "name": "n8n workflow engine",
        "purpose": "Run and export the automation as importable workflow JSON",
        "creds": [("N8N_BASE_URL", "Your n8n instance"), ("N8N_API_KEY", "Created in n8n settings")],
        "security": ["Do not embed credentials in exported workflow JSON; reference n8n credential names only."],
        "cost": ("n8n hosting", "unknown", "Self-hosting is possible; the hosted plan is paid. Verify current terms and licence before using it for client work."),
    },
    "crm": {
        "kw": ["crm", "hubspot", "zoho", "salesforce", "pipedrive"],
        "name": "CRM integration (official API)",
        "purpose": "Create and update contacts, deals or notes",
        "creds": [("CRM_API_TOKEN", "OAuth or private-app token from the client's CRM")],
        "security": ["Request least-privilege scopes; the client owns the CRM credentials."],
        "cost": ("CRM API usage", "unknown", "Depends on the client's CRM plan and API limits."),
    },
    "email": {
        "kw": ["email", "e-mail", "smtp", "gmail", "follow-up", "follow up"],
        "name": "Email sending (official API or SMTP)",
        "purpose": "Send replies or follow-ups",
        "creds": [("EMAIL_OAUTH_CLIENT_ID", "Or SMTP credentials from the sender's provider"), ("EMAIL_OAUTH_CLIENT_SECRET", "Paired with the client id")],
        "security": ["Include an unsubscribe path for non-transactional mail; draft first, send only with approval."],
        "cost": ("Email sending", "unknown", "Free tiers exist at some providers; verify limits."),
    },
    "calendar": {
        "kw": ["appointment", "booking", "calendar", "schedule a", "reschedul"],
        "name": "Calendar/booking API (for example Google Calendar)",
        "purpose": "Check availability and create bookings",
        "creds": [("CALENDAR_OAUTH_CLIENT_ID", "Google Cloud OAuth client"), ("CALENDAR_OAUTH_CLIENT_SECRET", "Paired with the client id")],
        "security": ["Ask only for the calendar scopes needed."],
        "cost": ("Calendar API", "free", "Usually no per-call fee, but quotas apply; verify."),
    },
    "payments": {
        "kw": ["payment", "invoice", "checkout", "razorpay", "stripe"],
        "name": "Payment provider (official API)",
        "purpose": "Create payment links or verify payments",
        "creds": [("PAYMENT_API_KEY_ID", "Provider dashboard; use test keys first"), ("PAYMENT_API_SECRET", "Provider dashboard")],
        "security": ["Never store or log card data; use hosted checkout or payment links and verify webhook signatures."],
        "cost": ("Payment processing fee", "usage_based", "Charged by the provider per transaction; the client pays the provider directly."),
    },
    "sheets": {
        "kw": ["google sheet", "spreadsheet", "excel"],
        "name": "Spreadsheet API",
        "purpose": "Read or append rows",
        "creds": [("SHEETS_OAUTH_CLIENT_ID", "Google Cloud OAuth client")],
        "security": ["Restrict to the one spreadsheet needed."],
        "cost": ("Sheets API", "free", "Quotas apply; verify."),
    },
    "llm": {
        "kw": [" ai ", "ai-", "ai ", "gpt", "llm", "chatbot", "claude", "gemini", "classif", "summar", "assistant", "qualif", "draft"],
        "name": "LLM provider API",
        "purpose": "Classify, summarise or draft text",
        "creds": [("LLM_API_KEY", "From the chosen model provider")],
        "security": ["Treat model input as untrusted (prompt injection); validate model output against a schema before acting on it."],
        "cost": ("Model tokens", "usage_based", "Billed per token. Cache repeated results and set a per-run cap; not estimated here."),
    },
    "website": {
        "kw": ["website", "landing page", "web page", "dashboard"],
        "name": "Static or app hosting",
        "purpose": "Serve the page or dashboard",
        "creds": [],
        "security": ["Escape all user-supplied text; add rate limiting to any public form."],
        "cost": ("Hosting", "unknown", "Free static hosting exists; verify limits for the chosen host."),
    },
}

PERSONAL_DATA_WORDS = [
    "customer", "lead", "enquir", "inquir", "contact", "patient", "client", "phone", "email", "appointment", "whatsapp",
]

FEATURE_HINTS = [
    (["whatsapp"], "Receive inbound WhatsApp messages through a signature-verified webhook"),
    (["whatsapp"], "Reply through the official WhatsApp Business API"),
    (["lead", "enquir", "inquir"], "Capture and validate lead or enquiry details"),
    (["classif", "qualif"], "Classify or qualify each incoming item"),
    (["draft", "reply", "respond"], "Draft a response for review"),
    (["appointment", "booking", "calendar"], "Offer and record appointment slots"),
    (["follow-up", "follow up", "reminder"], "Schedule follow-ups"),
    (["crm"], "Sync records to the CRM"),
    (["instagram", "reel"], "Prepare content for authorised publishing"),
    (["dashboard", "report"], "Show results in a simple dashboard or report"),
]
