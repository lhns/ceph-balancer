"""The retry in cycle.sh keys on a message of the vendored placementoptimizer.py; a re-vendoring must not drop it."""
import os
import re
import unittest

from common import CONTAINER

OPTIMIZER = os.path.join(os.path.dirname(CONTAINER), "placementoptimizer.py")


class RetryContract(unittest.TestCase):
    def test_epoch_err_is_in_the_optimizer(self):
        with open(os.path.join(CONTAINER, "cycle.sh"), encoding="utf-8") as f:
            m = re.search(r"^epoch_err='([^']+)'$", f.read(), re.M)
        self.assertIsNotNone(m, "cycle.sh has no epoch_err='...' assignment")
        with open(OPTIMIZER, encoding="utf-8") as f:
            self.assertIn(m.group(1), f.read(), "cycle.sh retries on a message the optimizer no longer raises")


if __name__ == "__main__":
    unittest.main()
