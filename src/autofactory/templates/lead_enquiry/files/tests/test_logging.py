import logging
import unittest

from leadflow.logsafe import mask_contact
from leadflow.models import ValidationError
from leadflow.service import EnquiryService


class Capture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append(record.getMessage())


class LoggingTests(unittest.TestCase):
    def setUp(self):
        self.cap = Capture()
        self.logger = logging.getLogger("leadflow")
        self.logger.addHandler(self.cap)
        self.logger.setLevel(logging.INFO)
        self.addCleanup(self.logger.removeHandler, self.cap)

    def test_logs_contain_neither_message_text_nor_raw_contact(self):
        svc = EnquiryService("Test Clinic")
        svc.handle({"name": "Asha Test", "contact": "asha.test@example.com", "message": "My tooth hurts, call 9876543210 please"})
        svc.handle({"name": "Asha Test", "contact": "asha.test@example.com", "message": "My tooth hurts, call 9876543210 please"})
        with self.assertRaises(ValidationError):
            svc.handle({"name": "Bad", "contact": "asha.test@example.com"})
        joined = "\n".join(self.cap.lines)
        self.assertTrue(self.cap.lines)
        for sensitive in ("asha.test@example.com", "9876543210", "tooth hurts", "Asha"):
            self.assertNotIn(sensitive, joined)

    def test_mask_contact(self):
        self.assertEqual(mask_contact("asha@example.com"), "a***@example.com")
        self.assertEqual(mask_contact("+91 98765 43210"), "***210")


if __name__ == "__main__":
    unittest.main()
