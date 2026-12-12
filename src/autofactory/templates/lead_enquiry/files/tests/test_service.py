import unittest

from leadflow.models import ValidationError
from leadflow.service import EnquiryService

GOOD = {"name": "Asha Test", "contact": "asha.test@example.com", "message": "Can I book a check-up next week?"}
EXPECTED_KEYS = {"schema_version", "enquiry_id", "duplicate", "received", "classification", "draft_reply", "next_action", "sent"}


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.svc = EnquiryService("Test Clinic")

    def test_result_structure(self):
        r = self.svc.handle(GOOD)
        self.assertEqual(set(r), EXPECTED_KEYS)
        self.assertEqual(r["classification"]["category"], "appointment")
        self.assertEqual(r["next_action"], "human_review")

    def test_nothing_is_ever_sent(self):
        r = self.svc.handle(GOOD)
        self.assertIs(r["sent"], False)
        self.assertEqual(r["draft_reply"]["status"], "draft")
        self.assertIs(r["draft_reply"]["requires_human_approval"], True)

    def test_contact_is_masked_in_result(self):
        r = self.svc.handle(GOOD)
        self.assertNotIn("asha.test@example.com", str(r))
        self.assertEqual(r["received"]["contact_masked"], "a***@example.com")

    def test_reply_makes_no_price_or_time_promises(self):
        for msg in ("How much is whitening?", "Book me for tomorrow 9am", "emergency, bleeding"):
            text = self.svc.handle({**GOOD, "message": msg})["draft_reply"]["text"]
            self.assertFalse(any(ch.isdigit() or ch in "$₹" for ch in text), text)

    def test_duplicate_message_id_returns_same_result_flagged(self):
        a = self.svc.handle({**GOOD, "message_id": "m-1"})
        b = self.svc.handle({**GOOD, "message_id": "m-1", "message": "different text, same id"})
        self.assertFalse(a["duplicate"])
        self.assertTrue(b["duplicate"])
        self.assertEqual(a["enquiry_id"], b["enquiry_id"])

    def test_duplicate_without_message_id_detected_by_content(self):
        a, b = self.svc.handle(GOOD), self.svc.handle(GOOD)
        self.assertEqual((a["duplicate"], b["duplicate"]), (False, True))

    def test_different_enquiries_get_different_ids(self):
        a = self.svc.handle(GOOD)
        b = self.svc.handle({**GOOD, "message": "How much is a filling?"})
        self.assertNotEqual(a["enquiry_id"], b["enquiry_id"])

    def test_invalid_payload_raises_and_stores_nothing(self):
        with self.assertRaises(ValidationError):
            self.svc.handle({"name": "x"})
        self.assertEqual(len(self.svc._seen), 0)

    def test_emergency_enquiry_is_high_urgency(self):
        r = self.svc.handle({**GOOD, "message": "Severe pain and swelling, please help"})
        self.assertEqual(r["classification"]["urgency"], "high")


if __name__ == "__main__":
    unittest.main()
