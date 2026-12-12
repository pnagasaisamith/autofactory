# Security notes

- Treat every enquiry as untrusted input. It is validated, length-limited and only ever matched against keyword lists; it is never executed or used as an instruction.
- This package never sends a message and holds no credentials for any messaging provider. Replies are drafts for a human to approve.
- Logs contain ids, categories, counts and masked contact details. They never contain the enquiry text or a raw email address or phone number.
- The HTTP server binds to 127.0.0.1 by default. If you expose it, put it behind TLS and set `LEADFLOW_API_KEY`. The built-in rate limit is per process and in memory.
- Deduplication state is in memory and is lost on restart.
- Before connecting a real channel (for example the WhatsApp Business Platform), you must add webhook signature verification, an opt-in record, and storage with a retention policy. None of this exists yet.

To report a problem, contact the maintainer who gave you this package.
