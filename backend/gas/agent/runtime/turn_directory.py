"""Best-effort cleanup for temporary directories owned by a single model call."""
import logging
import os
import tempfile
import threading
import time


class TurnDirectory(tempfile.TemporaryDirectory):
    """Never let a lingering CLI handle replace a reply, cancellation or timeout."""

    def __init__(self, *, prefix: str):
        super().__init__(prefix=prefix)
        self._identity = os.lstat(self.name)

    def cleanup(self):
        try:
            super().cleanup()
        except OSError:
            # TemporaryDirectory detaches its finalizer before removing the tree.
            # A Windows process may not have released its working directory yet.
            try:
                threading.Thread(target=self._retry, daemon=True, name="gc-temp-cleanup").start()
            except RuntimeError:
                logging.getLogger(__name__).warning("Model scratch cleanup worker unavailable")

    def _retry(self):
        for delay in (.08, .25, 1, 3, 8):
            time.sleep(delay)
            try:
                current = os.lstat(self.name)
                if not current.st_ino or not os.path.samestat(current, self._identity):
                    return  # The name was reused. Do not touch its new owner.
                super().cleanup()
                return
            except FileNotFoundError:
                return
            except OSError:
                continue
        logging.getLogger(__name__).warning("Model scratch directory still busy after bounded retries")
