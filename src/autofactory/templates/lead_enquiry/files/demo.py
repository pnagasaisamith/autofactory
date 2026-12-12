"""Run the sample enquiries (synthetic data) through the automation and print the results.

    python demo.py                 # print one result per sample enquiry
    python demo.py --write-example # also write examples/response.json from examples/request.json
"""

import json
import sys
from pathlib import Path

from leadflow.models import ValidationError
from leadflow.service import EnquiryService

HERE = Path(__file__).parent


def main(argv: list[str]) -> int:
    svc = EnquiryService()
    if "--write-example" in argv:
        request = json.loads((HERE / "examples" / "request.json").read_text(encoding="utf-8"))
        (HERE / "examples" / "response.json").write_text(json.dumps(svc.handle(request), indent=2) + "\n", encoding="utf-8")
        print("wrote examples/response.json")
    for line in (HERE / "examples" / "enquiries.sample.jsonl").read_text(encoding="utf-8").splitlines():
        payload = json.loads(line)
        try:
            r = svc.handle(payload)
            print(f"{r['enquiry_id']}  {r['classification']['category']:<12} urgency={r['classification']['urgency']:<7} duplicate={r['duplicate']}")
        except ValidationError as e:
            print("rejected:", ", ".join(f"{x['field']} {x['error']}" for x in e.errors))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
