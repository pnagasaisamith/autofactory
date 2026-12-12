"""Template: lead_enquiry. Validate a customer enquiry, classify it, draft a reply for human review."""

from __future__ import annotations

from pathlib import Path

from .. import Template, register

TEMPLATE = register(
    Template(
        id="lead_enquiry",
        version="1",
        title="Lead-enquiry classifier and reply drafter",
        root=Path(__file__).parent,
        required_any=("enquiry", "enquiries", "inquiry", "inquiries"),
        keywords=("lead", "classif", "draft", "reply", "respond", "whatsapp", "customer"),
        test_to_source={
            "tests.test_classify": ("leadflow/classify.py",),
            "tests.test_validation": ("leadflow/models.py",),
            "tests.test_service": ("leadflow/service.py", "leadflow/reply.py", "leadflow/classify.py"),
            "tests.test_logging": ("leadflow/logsafe.py", "leadflow/service.py"),
            "tests.test_server": ("leadflow/server.py", "leadflow/service.py"),
        },
        faults=("classify_urgency_inverted",),
        design={
            "components": [
                ("leadflow.models", "Validate and normalise the incoming enquiry payload; reject unknown fields and bad values"),
                ("leadflow.classify", "Keyword-rule classification into emergency, appointment, pricing or general, with an urgency"),
                ("leadflow.reply", "Draft a reply per category; always a draft that needs human approval; no promises"),
                ("leadflow.service", "Orchestrate validate, deduplicate, classify, draft; return one structured result"),
                ("leadflow.logsafe", "Structured logging with masked contact details and no message text"),
                ("leadflow.server", "Standard-library HTTP API with optional API key, body limit and rate limit"),
            ],
            "data_flow": [
                "Client POSTs a JSON enquiry to /v1/enquiries.",
                "The server checks the API key, rate limit, content type and size.",
                "The service validates the payload; invalid payloads return field errors and are not stored.",
                "The service derives a dedupe key (message_id, else a hash of channel, contact and message); a repeat returns the stored result flagged duplicate.",
                "The classifier matches keywords; the reply module drafts text for the category.",
                "A structured result is returned with next_action human_review and sent false. Nothing is sent anywhere.",
            ],
            "api_contracts": [
                {
                    "method": "POST",
                    "path": "/v1/enquiries",
                    "request_summary": "JSON object: name, contact (email or phone), message (max 2000 chars), optional channel, message_id, received_at",
                    "success_response": "200 JSON: schema_version, enquiry_id, duplicate, received (masked), classification, draft_reply, next_action, sent=false",
                    "errors": ["400 bad JSON", "401 bad API key", "413 body too large", "415 wrong content type", "422 field errors", "429 rate limited", "500 internal error (no details)"],
                },
                {
                    "method": "GET",
                    "path": "/healthz",
                    "request_summary": "none",
                    "success_response": "200 {\"ok\": true}",
                    "errors": [],
                },
            ],
            "data_model": [
                "Enquiry: channel, name, contact, message, message_id?, received_at?",
                "Result: enquiry_id, duplicate, received (masked contact), classification, draft_reply, next_action, sent",
                "Dedupe memory: in-process LRU of 10,000 results; lost on restart",
            ],
            "auth": "Optional shared API key in the X-API-Key header (LEADFLOW_API_KEY); constant-time comparison. No user accounts.",
            "error_handling": [
                "Validation errors return field names and reasons, never the submitted values.",
                "Unexpected errors return a generic 500 and log only the event name.",
                "Duplicate submissions are idempotent.",
            ],
            "rate_limits": "In-process limit of 60 requests per 60 seconds across all clients (configurable in code); not shared between processes.",
            "external_dependencies": ["None: Python 3.11+ standard library only"],
            "deployment_topology": "Single process on one host, bound to 127.0.0.1 by default. Put behind TLS and a reverse proxy before exposing it.",
            "testing_strategy": [
                "Unit tests for validation, classification and the service",
                "HTTP tests against an in-process server on an ephemeral port",
                "Log-safety test: no message text or raw contact in logs",
                "Static safety scan, secret scan, dependency check, smoke run of demo.py",
            ],
        },
    )
)
