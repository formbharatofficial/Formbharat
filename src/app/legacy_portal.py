"""Portal-specific helpers stay in the tree until a live generic fill succeeds.

They run only when FORMBHARAT_LEGACY_PORTAL_CODE=1. The default fill path
does not call them.
"""

import os


def legacy_portal_enabled():
    return os.environ.get("FORMBHARAT_LEGACY_PORTAL_CODE", "").strip() == "1"
