"""Shared account field validators for the HTTP and application layers."""

import re
from zoneinfo import available_timezones


def email(email: str) -> str:
    """Return a valid dot-atom email address or raise ValueError without normalizing its case."""
    # Define a regex pattern for email addresses
    # A local part is a dot-atom: dots may separate atoms but may not lead,
    # trail, or repeat. Folding `.` into the atom character class allowed all
    # three malformed forms through.
    pattern = r"^[\w!#$%&'*+\-/=?^_`{|}~]+(?:\.[\w!#$%&'*+\-/=?^_`{|}~]+)*@([\w-]+\.)+[\w-]{2,}$"
    # Reject trailing newlines as well as other unconsumed input.
    if re.fullmatch(pattern, email) is not None:
        return email

    error = f"{email} is not a valid email."
    raise ValueError(error)


def timezone(timezone_string: str) -> str:
    """Return a recognized time zone or raise ValueError."""
    if timezone_string and timezone_string in available_timezones():
        return timezone_string

    error = f"{timezone_string} is not a valid timezone."
    raise ValueError(error)
