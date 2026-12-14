"""Fake credential-shaped values for masking tests.

They are assembled at runtime so secret scanners (gitleaks) do not flag the source.
They are not real credentials.
"""

FAKE_ACCESS_KEY_ID = "AKIA" + "ABCDEFGHIJKLMNOP"
FAKE_TEMP_ACCESS_KEY_ID = "ASIA" + "ABCDEFGHIJKLMNOP"
FAKE_SECRET_ACCESS_KEY = "ab/+" * 10  # 40 chars, like a secret key
FAKE_SESSION_TOKEN = "IQoJb3JpZ2lu" + "X2VjEXAMPLETOKENVALUE"
