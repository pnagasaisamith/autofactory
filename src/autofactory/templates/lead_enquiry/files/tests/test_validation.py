import unittest

from leadflow.models import MAX_MESSAGE, ValidationError, validate_payload

GOOD = {"name": "Asha Test", "contact": "asha.test@example.com", "message": "Can I book a check-up?"}


def errors_for(payload):
    with unittest.TestCase().assertRaises(ValidationError) as cm:
        validate_payload(payload)
    return cm.exception.errors


class ValidationTests(unittest.TestCase):
    def test_valid_minimal_payload(self):
        e = validate_payload(GOOD)
        self.assertEqual((e.channel, e.name), ("web", "Asha Test"))

    def test_phone_contact_accepted(self):
        self.assertEqual(validate_payload({**GOOD, "contact": "+91 98765 43210"}).contact, "+91 98765 43210")

    def test_missing_required_fields_are_all_reported(self):
        fields = {e["field"] for e in errors_for({})}
        self.assertEqual(fields, {"name", "contact", "message"})

    def test_bad_contact(self):
        self.assertEqual(errors_for({**GOOD, "contact": "not-a-contact"})[0]["field"], "contact")

    def test_message_too_long(self):
        self.assertEqual(errors_for({**GOOD, "message": "x" * (MAX_MESSAGE + 1)})[0]["field"], "message")

    def test_unknown_field_rejected(self):
        self.assertIn("unknown field", [e["error"] for e in errors_for({**GOOD, "is_admin": True})])

    def test_non_object_payload(self):
        for bad in (None, [], "text", 5):
            self.assertEqual(errors_for(bad)[0]["field"], "$")

    def test_non_string_values(self):
        self.assertEqual(errors_for({**GOOD, "name": 5})[0]["error"], "must be a string")

    def test_invalid_channel(self):
        self.assertEqual(errors_for({**GOOD, "channel": "carrier-pigeon"})[0]["field"], "channel")

    def test_bad_message_id(self):
        self.assertEqual(errors_for({**GOOD, "message_id": "../etc/passwd"})[0]["field"], "message_id")

    def test_control_characters_rejected(self):
        self.assertEqual(errors_for({**GOOD, "message": "hi\x00there"})[0]["error"], "contains control characters")

    def test_errors_never_echo_submitted_values(self):
        submitted = "not-a-contact-value-12345"
        errs = errors_for({**GOOD, "contact": submitted})
        self.assertNotIn(submitted, str(errs))


if __name__ == "__main__":
    unittest.main()
