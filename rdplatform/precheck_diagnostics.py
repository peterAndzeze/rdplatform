"""Extract compact local model context from a fixed repository check receipt."""

import re
from collections import Counter
from hashlib import sha256
from pathlib import PurePosixPath


CASE = re.compile(r"^(?:FAIL|ERROR): ([A-Za-z_][A-Za-z0-9_.]{0,120})(?: \([^\r\n]+\))?$")
ASSERTION = re.compile(r"^AssertionError: (-?[0-9]{1,5} != -?[0-9]{1,5})(?:\s+:\s+usage: ([A-Za-z0-9_.-]{1,150})(?:\s|$)|\s|$)")
CLI_ERROR = re.compile(r"^([A-Za-z0-9_.-]{1,150}): error: (.+)$")
MAX_CASE_DETAILS = 6
MAX_MESSAGE = 180


def from_receipt(receipt, feedback, paths):
    """Use only output whose fixed request, suite and digest match the retry."""
    if not isinstance(receipt, dict) or not isinstance(check := receipt.get("check"), dict):
        return []
    output, returncode = check.get("output"), check.get("returncode")
    if (not isinstance(output, str) or type(returncode) is not int or returncode != 1
            or any(receipt.get(key) != feedback.get(key) for key in ("request", "repo", "base"))
            or check.get("suite") != feedback.get("suite")
            or sha256(output.encode("utf-8")).hexdigest() != feedback.get("check_sha256")):
        return []
    candidates = Counter(PurePosixPath(path).name for path in paths)
    allowed = set(feedback.get("cases") or ())
    details, current, pending_program = [], None, None
    for line in output.splitlines():
        expected_program, pending_program = pending_program, None
        if header := CASE.fullmatch(line):
            if current and len(current) > 1 and current not in details:
                details.append(current)
                if len(details) == MAX_CASE_DETAILS:
                    return details
            current = {"case": header[1]} if header[1] in allowed else None
        elif current is not None:
            if assertion := ASSERTION.match(line):
                current.setdefault("assertion", assertion[1])
                if candidates[assertion[2]] == 1:
                    pending_program = assertion[2]
            elif expected_program and (error := CLI_ERROR.fullmatch(line)):
                if error[1] == expected_program and error[2].isprintable() and "program_error" not in current:
                    current.update(program_error=error[2][:MAX_MESSAGE], program=expected_program)
    if current and len(current) > 1 and current not in details:
        details.append(current)
    return details
