"""Lead capture, conversion and revenue (Modules K/L).

Owner rules baked in: the system only DRAFTS messages and prepares proposals; the owner sends them and sets every price.
No free-trial offers, no invented client counts or results, no delivery dates or contractual promises in drafts.
Pipeline value is an estimate and is never added to revenue; booked, collected and costs are separate ledgers.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import store
from .config import Settings
from .db import Database
from .redact import redact_text

STAGES = ["NEW", "QUALIFIED", "CONTACTED", "DISCOVERY", "PROPOSAL", "WON", "LOST"]
NEXT = {"NEW": ["QUALIFIED"], "QUALIFIED": ["CONTACTED"], "CONTACTED": ["DISCOVERY"], "DISCOVERY": ["PROPOSAL"], "PROPOSAL": ["WON"], "WON": [], "LOST": []}
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
_PHONE = re.compile(r"^\+?[0-9][0-9 \-()]{5,18}[0-9]$")
FORBIDDEN_IN_DRAFTS = ("free trial", "guarantee", "discount", "% off", "delivered by", "within 24", "limited time")


class LeadIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    contact: str = Field(min_length=5, max_length=254)
    consent: bool  # must be true: contact details are only stored with consent to be contacted
    business: str = Field(default="", max_length=150)
    problem: str = Field(default="", max_length=2000)
    requested_features: str = Field(default="", max_length=1000)
    budget_text: str = Field(default="", max_length=100)  # free text as given; never parsed into revenue

    @field_validator("contact")
    @classmethod
    def _contact(cls, v: str) -> str:
        if not (_EMAIL.match(v) or _PHONE.match(v)):
            raise ValueError("contact must be an email address or a phone number")
        return v

    @field_validator("consent")
    @classmethod
    def _consent(cls, v: bool) -> bool:
        if v is not True:
            raise ValueError("consent to be contacted is required")
        return v


class LeadService:
    def __init__(self, db: Database, settings: Settings):
        self.db, self.s = db, settings

    # ---------------- capture ----------------
    def capture(self, lead: LeadIn, source: str, campaign_ref: str | None = None) -> dict[str, Any]:
        """Create a lead, resolving campaign_ref to its content item and project. Duplicate (contact+campaign) returns the existing lead."""
        c0 = self.db.conn()
        project_id = None
        if campaign_ref:
            row = c0.execute("SELECT project_id FROM content_items WHERE campaign_ref=?", (campaign_ref,)).fetchone()
            if row is None:
                campaign_ref = None  # unknown ref: keep the lead, do not invent a link
            else:
                project_id = row["project_id"]
        key = hashlib.sha256(f"{lead.contact.lower()}|{campaign_ref}".encode()).hexdigest()[:12]
        lid = "lead_" + key
        now = time.time()
        clean = {k: redact_text(v)[0] if isinstance(v, str) else v for k, v in lead.model_dump().items()}
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM leads WHERE id=?", (lid,)).fetchone():
                return self.get(lid)
            c.execute("INSERT INTO leads(id,name,business,contact,consent,source,project_id,campaign_ref,problem,requested_features,budget_text,stage,created_at,updated_at)"
                      " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (lid, clean["name"], clean["business"], clean["contact"], 1, source, project_id, campaign_ref, clean["problem"], clean["requested_features"], clean["budget_text"], "NEW", now, now))
            c.execute("INSERT INTO lead_events(ts,lead_id,kind,detail) VALUES(?,?,?,?)", (now, lid, "captured", f"source={source} campaign={campaign_ref}"))
            store.log_event(c, "info", "leads", f"New lead captured via {source}", project_id, None, {"lead_id": lid})
        return self.get(lid)

    # ---------------- reads ----------------
    def get(self, lid: str) -> dict[str, Any]:
        r = self.db.conn().execute("SELECT * FROM leads WHERE id=?", (lid,)).fetchone()
        if r is None:
            raise KeyError(lid)
        d = dict(r)
        d["events"] = store.rows(self.db.conn().execute("SELECT ts,kind,detail FROM lead_events WHERE lead_id=? ORDER BY id", (lid,)))
        d["proposals"] = store.rows(self.db.conn().execute("SELECT * FROM proposals WHERE lead_id=? ORDER BY created_at", (lid,)))
        return d

    def list(self, stage: str | None = None) -> list[dict[str, Any]]:
        q = "SELECT * FROM leads" + (" WHERE stage=?" if stage else "") + " ORDER BY created_at DESC"
        return store.rows(self.db.conn().execute(q, (stage,) if stage else ()))

    def trace(self, lid: str) -> dict[str, Any]:
        """enquiry -> lead -> campaign -> content item -> project -> release: the attribution chain."""
        c = self.db.conn()
        lead = self.get(lid)
        item = c.execute("SELECT id,platform,status,url,campaign_ref FROM content_items WHERE campaign_ref=?", (lead["campaign_ref"],)).fetchone() if lead["campaign_ref"] else None
        proj = c.execute("SELECT id,title,status FROM projects WHERE id=?", (lead["project_id"],)).fetchone() if lead["project_id"] else None
        repo = c.execute("SELECT url,target,status FROM publications WHERE project_id=? AND kind='repo'", (lead["project_id"],)).fetchone() if lead["project_id"] else None
        return {"lead": lid, "source": lead["source"], "campaign_ref": lead["campaign_ref"], "content": dict(item) if item else None,
                "project": dict(proj) if proj else None, "repo": dict(repo) if repo else None, "attributed": bool(item and proj)}

    # ---------------- stage / follow-up / notes ----------------
    def set_stage(self, lid: str, stage: str) -> None:
        lead = self.get(lid)
        if stage not in STAGES:
            raise ValueError("unknown stage")
        if lead["stage"] in ("WON", "LOST"):
            raise ValueError(f"{lead['stage']} is final")
        if stage != "LOST" and stage not in NEXT[lead["stage"]]:
            raise ValueError(f"cannot move {lead['stage']} -> {stage}; next allowed: {NEXT[lead['stage']] or 'none'}")
        if stage == "WON" and not any(p["owner_approved"] and p["price_inr"] for p in lead["proposals"]):
            raise ValueError("a deal can only be WON after the owner approved a priced proposal")
        with self.db.tx() as c:
            c.execute("UPDATE leads SET stage=?, updated_at=? WHERE id=?", (stage, time.time(), lid))
            c.execute("INSERT INTO lead_events(ts,lead_id,kind,detail) VALUES(?,?,?,?)", (time.time(), lid, "stage", f"{lead['stage']} -> {stage}"))

    def set_followup(self, lid: str, when: float | None) -> None:
        self.get(lid)
        with self.db.tx() as c:
            c.execute("UPDATE leads SET next_followup=?, updated_at=? WHERE id=?", (when, time.time(), lid))
            c.execute("INSERT INTO lead_events(ts,lead_id,kind,detail) VALUES(?,?,?,?)", (time.time(), lid, "followup", datetime.fromtimestamp(when, UTC).isoformat() if when else "cleared"))

    def due_followups(self, now: float | None = None) -> list[dict[str, Any]]:
        return store.rows(self.db.conn().execute("SELECT id,name,stage,next_followup FROM leads WHERE next_followup IS NOT NULL AND next_followup<=? AND stage NOT IN ('WON','LOST') ORDER BY next_followup", (now or time.time(),)))

    def add_note(self, lid: str, note: str) -> None:
        self.get(lid)
        note = redact_text(note)[0][:1000]
        with self.db.tx() as c:
            c.execute("UPDATE leads SET notes=COALESCE(notes||char(10),'')||?, updated_at=? WHERE id=?", (note, time.time(), lid))
            c.execute("INSERT INTO lead_events(ts,lead_id,kind,detail) VALUES(?,?,?,?)", (time.time(), lid, "note", note[:200]))

    # ---------------- AI assist (rule-based; drafts only) ----------------
    def assist(self, lid: str) -> dict[str, Any]:
        lead = self.get(lid)
        missing = [n for n, v in (("the problem they want solved", lead["problem"]), ("what they want built", lead["requested_features"]), ("their business", lead["business"])) if not v]
        label = "likely_fit" if lead["problem"] and lead["requested_features"] else "needs_more_information"
        actions = {
            "NEW": "Read the enquiry. If it fits, mark it QUALIFIED." + (f" Missing: {', '.join(missing)}." if missing else ""),
            "QUALIFIED": "Send the first reply yourself (a draft is below), then mark it CONTACTED.",
            "CONTACTED": "Book a short discovery call and set a follow-up date.",
            "DISCOVERY": "Write down the scope and draft a proposal; you set the price.",
            "PROPOSAL": "Follow up on the proposal. Pricing and any commitments are your decision.",
            "WON": "Record the booked amount, then payments as they arrive.", "LOST": "Record why, for the analytics.",
        }
        summary = f"{lead['name']}" + (f" ({lead['business']})" if lead["business"] else "") + f" via {lead['source']}. " + (f"Problem: {lead['problem'][:200]}" if lead["problem"] else "No problem stated.")
        return {"summary": summary, "classification": label, "classification_basis": "rule: problem and requested features both given" if label == "likely_fit" else "rule: problem or requested features missing",
                "next_action": actions[lead["stage"]], "draft_reply": self.draft_reply(lead), "status": "DRAFT_NOT_SENT: you send messages yourself"}

    def draft_reply(self, lead: dict[str, Any]) -> str:
        quote = f' You mentioned: "{lead["problem"][:160].strip()}".' if lead["problem"] else ""
        text = (f"Hi {lead['name'].split()[0]}, thanks for getting in touch.{quote} To see if I can help, could you tell me: "
                "which tools you use today for this, roughly how many enquiries or tasks you handle in a week, and who would need to approve the automated replies? "
                "Anything I build is scoped first and quoted as a one-time setup fee, and any third-party services are paid by you directly to the provider. "
                "Happy to talk it through on a short call.\n\n[your name]")
        assert not any(w in text.lower() for w in FORBIDDEN_IN_DRAFTS)
        return text

    # ---------------- proposals (draft; owner decides) ----------------
    def draft_proposal(self, lid: str) -> dict[str, Any]:
        lead = self.get(lid)
        scope: dict[str, Any] = {"client_problem": lead["problem"] or "to be confirmed on the discovery call", "requested": lead["requested_features"] or "to be confirmed",
                                 "delivery_date": "NOT SET: only the owner can commit to a date", "pricing": "NOT SET: the owner sets the price", "free_trial": "not offered"}
        if lead["project_id"]:
            art = self.db.conn().execute("SELECT path FROM artifacts WHERE project_id=? AND kind='requirements'", (lead["project_id"],)).fetchone()
            if art:
                from .artifacts import read_json

                spec = read_json(art["path"])
                scope["starting_point"] = spec["smallest_useful_v1"]
                scope["client_provides_credentials"] = sorted({c["name"] for c in spec["required_credentials"]})
                scope["third_party_costs_paid_by_client_directly"] = [f"{c['item']}: {c['note']}" for c in spec["operating_costs"]]
        pid = "prop_" + uuid.uuid4().hex[:8]
        now = time.time()
        with self.db.tx() as c:
            c.execute("INSERT INTO proposals(id,lead_id,status,scope_json,created_at,updated_at) VALUES(?,?,?,?,?,?)", (pid, lid, "DRAFT", json.dumps(scope), now, now))
            c.execute("INSERT INTO lead_events(ts,lead_id,kind,detail) VALUES(?,?,?,?)", (now, lid, "proposal_draft", pid))
        return {"id": pid, "scope": scope, "status": "DRAFT"}

    def set_price(self, prop_id: str, price_inr: int) -> None:
        if price_inr <= 0:
            raise ValueError("price must be positive")
        with self.db.tx() as c:
            cur = c.execute("UPDATE proposals SET price_inr=?, owner_approved=0, updated_at=? WHERE id=? AND status='DRAFT'", (price_inr, time.time(), prop_id))
            if cur.rowcount != 1:
                raise ValueError("proposal not found or no longer a draft")

    def approve_proposal(self, prop_id: str) -> None:
        with self.db.tx() as c:
            p = c.execute("SELECT price_inr FROM proposals WHERE id=? AND status='DRAFT'", (prop_id,)).fetchone()
            if p is None or not p["price_inr"]:
                raise ValueError("set a price before approving")
            c.execute("UPDATE proposals SET owner_approved=1, status='APPROVED', updated_at=? WHERE id=?", (time.time(), prop_id))

    def mark_sent(self, prop_id: str) -> None:
        """The owner records that THEY sent it. The system never sends."""
        with self.db.tx() as c:
            cur = c.execute("UPDATE proposals SET status='SENT_BY_OWNER', updated_at=? WHERE id=? AND status='APPROVED' AND owner_approved=1", (time.time(), prop_id))
            if cur.rowcount != 1:
                raise ValueError("only an owner-approved proposal can be marked sent")

    # ---------------- money ----------------
    def record_money(self, kind: str, amount_inr: int, lead_id: str | None = None, project_id: str | None = None, note: str = "") -> str:
        if kind not in ("booked", "collected", "cost", "support_cost"):
            raise ValueError("kind must be booked, collected, cost or support_cost")
        if amount_inr <= 0:
            raise ValueError("amount must be a positive whole number of rupees")
        if kind in ("booked", "collected"):
            if not lead_id:
                raise ValueError(f"{kind} money must be tied to a lead")
            lead = self.get(lead_id)
            if lead["stage"] != "WON":
                raise ValueError("booked and collected money can only be recorded for WON deals")
            project_id = project_id or lead["project_id"]
            booked = self._sum("booked", lead_id)
            if kind == "booked" and booked + amount_inr > max((p["price_inr"] or 0) for p in lead["proposals"] if p["owner_approved"]):
                raise ValueError("booked amount exceeds the owner-approved proposal price")
            if kind == "collected" and self._sum("collected", lead_id) + amount_inr > booked:
                raise ValueError("cannot collect more than was booked for this deal")
        mid = "mon_" + uuid.uuid4().hex[:8]
        with self.db.tx() as c:
            c.execute("INSERT INTO money(id,ts,kind,lead_id,project_id,amount_inr,note) VALUES(?,?,?,?,?,?,?)", (mid, time.time(), kind, lead_id, project_id, amount_inr, redact_text(note)[0][:200]))
        return mid

    def _sum(self, kind: str, lead_id: str | None = None, project_id: str | None = None) -> int:
        q, a = "SELECT COALESCE(SUM(amount_inr),0) s FROM money WHERE kind=?", [kind]
        if lead_id:
            q, a = q + " AND lead_id=?", a + [lead_id]
        if project_id:
            q, a = q + " AND project_id=?", a + [project_id]
        return int(self.db.conn().execute(q, a).fetchone()["s"])

    def revenue_report(self) -> dict[str, Any]:
        c = self.db.conn()
        booked, collected = self._sum("booked"), self._sum("collected")
        costs = self._sum("cost") + self._sum("support_cost")
        pipeline = c.execute("SELECT COALESCE(SUM(p.price_inr),0) s FROM proposals p JOIN leads l ON l.id=p.lead_id WHERE p.owner_approved=1 AND l.stage='PROPOSAL'").fetchone()["s"]
        counts = {r["stage"]: r["n"] for r in c.execute("SELECT stage, COUNT(*) n FROM leads GROUP BY stage")}
        qualified_plus = sum(counts.get(s, 0) for s in ("QUALIFIED", "CONTACTED", "DISCOVERY", "PROPOSAL", "WON"))
        per_project = {}
        for r in c.execute("SELECT project_id, kind, SUM(amount_inr) s FROM money WHERE project_id IS NOT NULL GROUP BY project_id, kind"):
            per_project.setdefault(r["project_id"], {})[r["kind"]] = int(r["s"])
        return {
            "currency": "INR",
            "booked_inr": booked, "collected_inr": collected, "outstanding_inr": booked - collected,
            "costs_inr": costs, "net_cash_inr": collected - costs,
            "pipeline_value_inr_ESTIMATE_not_revenue": int(pipeline),
            "leads": counts, "qualified_enquiries": qualified_plus,
            "conversion_won_over_qualified": round(counts.get("WON", 0) / qualified_plus, 3) if qualified_plus else None,  # None = unavailable, not zero
            "per_project": per_project,
        }
