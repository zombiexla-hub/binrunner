"""Test settings: never read the developer's real ~/.binrunner/config.yaml; name the test duplicate and the
test network share explicitly (the product default for write_projects is empty)."""
import os
import tempfile

os.environ["BINRUNNER_CONFIG"] = "/nonexistent/binrunner-test-config.yaml"
os.environ.setdefault("BINRUNNER_WRITE_PROJECTS", "PilotShow_BR")
os.environ.setdefault("BINRUNNER_DENY", "/Volumes/NAS")
os.environ.setdefault("BINRUNNER_NETWORK", "/Volumes/NAS")
# Its own writer lock, so the tests pass while a real Binrunner job is driving Avid.
os.environ["BINRUNNER_WRITER_LOCK"] = os.path.join(tempfile.mkdtemp(prefix="binrunner-test-"), "writer.lock")
